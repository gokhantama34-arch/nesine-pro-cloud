# -*- coding: utf-8 -*-
import os
import sqlite3
import datetime
import threading

USER_HOME = os.path.expanduser("~")
WORKSPACE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("NESINE_DB_PATH") or os.path.join(WORKSPACE_DIR, "match_history.db")
HOME_DB_PATH = os.path.join(USER_HOME, "match_history.db")
OBSIDIAN_MAIN_DIR = os.environ.get("NESINE_REPORTS_DIR") or os.path.join(USER_HOME, "Desktop", "Bytama", "Mac_Analizleri")

REEF_VERSION = "Reef Harness v41.0 Kalibreli Düşünce Yapısı + Deplasman/KG Kalkanı + Veri Ağı + 5+/6+ Gol — PC=Telefon=Bulut"

_INITIALIZED_DB_PATHS = set()
_INIT_LOCK = threading.Lock()

DEFAULT_ELITE_LEAGUES = [
    'turkiye super lig', 'süper lig', 'turkiye 1. lig', 'ingiltere premier', 'premier league', 'championship',
    'la liga', 'laliga', 'ispanya 2. lig', 'serie a', 'serie b', 'bundesliga', '2. bundesliga',
    'ligue 1', 'ligue 2', 'sampiyonlar', 'şampiyonlar', 'champions league', 'avrupa ligi', 'europa league',
    'konferans ligi', 'conference league', 'uefa uluslar ligi', 'eredivisie', 'primeira', 'portekiz super',
    'pro league', 'belcika pro', 'eliteserien', 'allsvenskan', 'superliga',
    'ekstraklasa', 'avusturya bundesliga', 'isvicre super', 'danimarka super',
    'brezilya serie a', 'brasileirao', 'arjantin primera lpf', 'iskocya premiership',
    'yunanistan super', 'cekya 1. lig'
]

DEFAULT_VETO_TEAMS = [
    ("Manchester Utd", "KURAL-48: Savunma ve yönetim krizi (0-3 Bournemouth)"),
    ("Atalanta", "KURAL-48: İç sahada savunma ve kilit açma krizi (0-0 Celtic, 4-4 Frosinone)"),
    ("Juventus", "KURAL-58: Savunmada bireysel hata krizi (0-2 Genoa)"),
    ("FC Schalke 04", "KURAL-59: Formsuz deplasman ve savunma çöküşü (0-2 Dresden)"),
    ("FC Groningen", "KURAL-61: Formda alt lig rakibine kupada elenme (0-2 Emmen)"),
    ("SK Sturm Graz", "KURAL-63: 2. lig deplasmanında 3 gol yiyerek elenme (2-3 Lustenau)"),
    ("Bayer Leverkusen", "KURAL-70: Üst üste 2 maçta 7 gol yiyen savunma çöküşü (0-3 Hoffenheim, 2-4 Stuttgart)"),
    ("Alanyaspor", "KURAL-80: 1. dakikada erken gol ve 5-0 deplasman çöküşü"),
    ("Newcastle United", "KURAL-80: Deplasman istikrarsızlığı ve skor koruyamama"),
    ("Charlton", "KURAL-39: İstikrarsız alt lig performansı"),
    ("RC Lens", "KURAL-88: Evinde tarihi savunma çöküşü (1-9 Como)"),
    ("Sunderland", "KURAL-90: Yeni hocalı rakibe karşı iç saha çöküşü (0-2 Dinamo Zagreb)"),
    ("SC Braga", "KURAL-54: Son 8 deplasmanda 1 galibiyet istikrarsızlığı"),
    ("Sevilla", "KURAL-76: La Liga alt sıra kilidine karşı deplasman istikrarsızlığı (0-1 Getafe)")
]

ALL_96_RULES = [
    ("KURAL-01", "Elit Lig Filtresi", "Filtre", "Sadece veri derinliği olan elit profesyonel ligler ve >=70 marketli maçlar analize alınır."),
    ("KURAL-02", "Sanal & E-Soccer Vetosu", "Filtre", "2x4, 2x5, Cyber, E-Soccer, U19 ve Kadın ligleri bültenden otomatik elenir."),
    ("KURAL-03", "Market Derinliği Barajı", "Filtre", "Market sayısı (MC) 70'in altında olan sığ bülten maçlarına bahis alınmaz."),
    ("KURAL-04", "Ağır Favori Oran Sıkışması", "Oran", "1.15 altı oranlı maçlar tek başına kupona eklenmez, gol barajıyla kombine edilir."),
    ("KURAL-05", "Ev Sahibi Kaleleri", "Taraf", "İç sahada maç başı <0.8 gol yiyen takımlara öncelik verilir."),
    ("KURAL-06", "Deplasman Fikstür Yorgunluğu", "Risk", "Avrupa dönüşü 72 saatten az dinlenen deplasman takımlarına düz MS 2 girilmez."),
    ("KURAL-07", "Derbi Kart & Taktik Sertliği", "Taraf", "Şehir derbilerinde ilk yarı kontrollü oyun ve düşük gol barajı beklenir."),
    ("KURAL-08", "Alt Sıra 6 Puanlık Maçlar", "Gol", "Küme düşme hattındaki iki takımın doğrudan maçında 3.5 Alt barajı korunur."),
    ("KURAL-09", "Hava ve Zemin Etkisi", "Gol", "Ağır kış şartları ve bozuk zeminde 2.5 Üst yerine taraf + 3.5 Alt tercih edilir."),
    ("KURAL-10", "Kupa Rotasyon Filtresi", "Risk", "Ulusal kupa erken turlarında ideal 11 açıklanmadan ağır favoriye yüksek güven verilmez."),
    ("KURAL-11", "Erken Gol Reaksiyon Kapasitesi", "Gol", "Geriye düştüğü maçlarda puan kazanma oranı yüksek takımlar Üst kuponuna alınır."),
    ("KURAL-12", "Duran Top Verimliliği", "Gol", "Korner ve duran top gol oranı %30 üstü olan ev sahipleri kilit açıcı olarak seçilir."),
    ("KURAL-13", "As Kaleci Eksikliği", "Risk", "Birinci kalecisi sakat/cezalı olan takıma Alt bahsi kapatılır."),
    ("KURAL-14", "Golcü Bağımlılığı", "Risk", "Takım gollerinin %45'inden fazlasını atan tek santrfor eksikse MS 1/2 girilmez."),
    ("KURAL-15", "Son 15 Dakika Kondisyon Çöküşü", "Gol", "75-90 arası en çok gol yiyen takımların maçlarında 1.5/2.5 Üst seçilir."),
    ("KURAL-16", "İskandinav Açık Oyun Derbileri", "Gol", "Eliteserien ve Allsvenskan üst sıra maçlarında 2.5 Üst / KG Var önceliklidir."),
    ("KURAL-17", "Ev Sahibi Hücum Reaksiyonu", "Vurgun", "Evinde yüksek xG üreten favorilere MS 1 & 1.5/2.5 Üst kombinasyonu uygulanır."),
    ("KURAL-18", "Deplasman Klas Farkı & 3.5 Alt Kontrolü", "Vurgun", "Deplasman favorisinin 0-1, 0-2, 1-2 kontrollü galibiyeti için MS 2 & 3.5 Alt seçilir."),
    ("KURAL-19", "Orta Saha Merkez Üstünlüğü", "Taraf", "Topa sahip olma ve ikili mücadele üstünlüğü net olan tarafa öncelik verilir."),
    ("KURAL-20", "Kırmızı Kart Disiplinsizliği", "Risk", "Sezon içinde 4+ kırmızı kart gören agresif savunmalara banko kuponda güvenilmez."),
    ("KURAL-21", "İç Saha Yenilmezlik Serisi", "Taraf", "Evinde 6+ maçtır yenilmeyen takımların karşısına deplasman bankosu yazılmaz."),
    ("KURAL-22", "Deplasman Kontra Atak Hızı", "Gol", "Hızlı kanat geçişi yapan deplasman favorilerine 2 & 1.5 Üst oynanır."),
    ("KURAL-23", "Bundesliga Hücum Ritmi", "Gol", "Bundesliga ve 2. Bundesliga'da favori galibiyetleri 1.5/2.5 Üst ile birleştirilir."),
    ("KURAL-24", "La Liga Düşük Tempo Kalkanı", "Gol", "La Liga orta sıra maçlarında 3.5 Alt kalkanı standart olarak kullanılır."),
    ("KURAL-25", "Serie A Taktik Disiplin", "Gol", "Serie A'da skor üstünlüğünü koruyan favorilerde 4.5 Alt / 3.5 Alt kalkanı uygulanır."),
    ("KURAL-26", "Premier Lig Tempo Farkı", "Gol", "Premier Lig'de ilk 6 takımının iç saha maçlarında MS 1 & 1.5 Üst / 4.5 Alt seçilir."),
    ("KURAL-27", "Süper Lig İç Saha Atmosferi", "Taraf", "Anadolu deplasmanlarında formda ev sahiplerine karşı istikrarsız favoriden kaçınılır."),
    ("KURAL-28", "Eredivisie Gol Barajı", "Gol", "Hollanda liglerinde dar Alt barajı (2.5 Alt) kullanılmaz."),
    ("KURAL-29", "Championship Fiziksel Denge", "Taraf", "Championship'te puanları yakın orta sıra maçları Sürpriz X kuponuna yönlendirilir."),
    ("KURAL-30", "Ligue 1 Savunma Blokları", "Gol", "Ligue 1'de PSG dışındaki iç saha favorilerinde 3.5 Alt / 4.5 Alt tercih edilir."),
    ("KURAL-31", "Primeira Liga Üç Büyükler Kalkanı", "Vurgun", "Sporting, Porto ve Benfica'nın lig maçlarında 1.5/2.5 Üst kombinasyonu kullanılır."),
    ("KURAL-32", "Belçika Pro Lig Geçiş Oyunu", "Gol", "Belçika'da iç saha favorileri zayıf deplasmanlara karşı 1 & 2.5 Üst ile değerlendirilir."),
    ("KURAL-33", "Kupon İçi Lig Çeşitliliği", "Algoritma", "Aynı kuponda tek bir ligden tüm maçların seçilmesi engellenir, risk dağıtılır."),
    ("KURAL-34", "Oran Değer (Value) Kontrolü", "Oran", "Kombine oranı 1.40'ın altında kalan düşük değerli bahisler ana vurgun kuponlarına alınmaz."),
    ("KURAL-35", "Sistem 3/4 Kalkanı", "Kasa", "Yüksek oranlı Kupon 1-4 her zaman Sistem 3, 4 yapısına uygun 4 maç olarak kurgulanır."),
    ("KURAL-36", "5. Kupon Süper Karma İdeal Yapı", "Kasa", "5. Kupon en yüksek güvenilirlikli 5 maçın geniş marjlı (1.5 Üst / 4.5 Alt) kombinasyonudur."),
    ("KURAL-37", "Çifte Şans + Alt Sigortası", "Gol", "Taraf riski barındıran kısır maçlarda 5. Kuponda ÇŞ 1X/X2 & 3.5 Alt sigortası kullanılır."),
    ("KURAL-38", "Maç Sonu Otopsi Zorunluluğu", "Algoritma", "Oynanan her maçın resmi skoru ve yatma/tutma kök nedeni SQLite veritabanına işlenir."),
    ("KURAL-39", "Dinamik VETO Listesi", "Risk", "Üst üste kupon yatıran istikrarsız takımlar VETO_TEAMS kara listesine alınır."),
    ("KURAL-40", "Günlük Kural Evrimi", "Algoritma", "Her günün otopsisinden çıkarılan yeni kurallar bir sonraki günün bültenine anında uygulanır."),
    ("KURAL-41", "İç Saha 1-0/2-0/2-1 Kalkanı (MS 1 & 3.5 Alt)", "Vurgun", "Ev favorisinin orta/alt sıra rakibe karşı 1-0, 2-0, 2-1 galibiyeti için MS 1 & 3.5 Alt seçilir (Lille 1-0 Lens @2.65, Hammarby 2-0 Sirius @2.70)."),
    ("KURAL-42", "Deplasman Hücum Patlaması (MS 2 & 2.5 Üst)", "Vurgun", "Açık liglerde deplasman favorisine MS 2 & 2.5 Üst oynanır (Monza 1-4 Napoli, Rizespor 3-4 Trabzonspor)."),
    ("KURAL-43", "Kilit Beraberlik 0-0 / 1-1 (MS X & 2.5 Alt)", "Vurgun", "Evinde beraberlik oranı yüksek denk güçlerin maçlarında MS X & 2.5 Alt seçilir (Lyngby 1-1 Randers @4.15, Kalmar 0-0 GAIS @4.05, Parma 0-0 Udinese @4.10)."),
    ("KURAL-44", "Oran-Kural Uyum Kilidi", "Algoritma", "Ters favoriye kural atanamaz! MS 1 sadece O_1 < O_2 ise, MS 2 sadece O_2 < O_1 ise atanır."),
    ("KURAL-45", "Clean-Sheet vs Açık Saha Ayrımı", "Gol", "Rakip gol beklentisi düşükse 1 & 3.5 Alt (Lille 1-0 Lens); iki takım da maç başı 2.0+ gol ortalamalıysa KG Var & 2.5 Üst (Elversberg 4-1 Mainz @1.90)."),
    ("KURAL-46", "İç Saha 88. Dk 4. Gol Kalkanı", "Gol", "Fark atacak ağır ev sahibinde (Frosinone 5-1, Roma 4-2, Köln 5-0) 3.5 Alt yerine 1 & 4.5 Alt veya 1 & 2.5 Üst seçilir."),
    ("KURAL-47", "Zirve Derbisi & İlk 4 Sıra 0-0 / 1-1 Kalkanı", "Gol", "İlk 4 sıradaki denk takımların derbilerinde (Górnik 0-0 Legia, Hearts 1-1 Rangers, Monaco 1-1 Lille, PSV 1-1 Feyenoord) MS X & 2.5 Alt seçilir."),
    ("KURAL-48", "Krizdeki Kulüpler Vetosu", "Risk", "Savunma krizi yaşayan (Man Utd, Atalanta, Juventus, Schalke, Groningen, Sturm Graz) takımlara taraf bahsi kapatılır."),
    ("KURAL-49", "İç Saha Kalkanı Oran Bandı (1.45 - 1.95)", "Vurgun", "KURAL-41 (MS 1 & 3.5 Alt) sadece ev sahibi oranı 1.45 - 1.95 arasındaki maçlara uygulanır; 2.00+ sınır oranlı ev sahibine 3.5 Alt verilmez."),
    ("KURAL-50", "EFL Trophy & League One A Takım Hücum Kilidi", "Gol", "EFL Trophy'de profesyonel ev sahibi A takımlara U21 karşısında (Blackpool 3-2, Port Vale 5-0, Shrewsbury 2-1) MS 1 & 2.5 Üst seçilir."),
    ("KURAL-51", "İskandinav Ağır Favori Rehavet Kalkanı", "Risk", "İskandinav liglerinde <=1.45 oranlı iç saha favorilerinde (Kopenhag 1-1, KuPS 1-1) düşük oranlı banko MS 1 tuzağına girilmez."),
    ("KURAL-52", "Denk Güçler İlk Yarı 0-0 / Düz X Kalkanı", "Taraf", "Serie B gibi dengeli liglerde gol barajı riskine karşı düz MS X (Pisa 3-3 Palermo @3.31) veya İY X seçilir."),
    ("KURAL-53", "Ağır İç Saha Favorisi & 2+ Gol Serisi Kalkanı", "Gol", "Evinde son 5 maçta 2+ gol atan veya kupada rakibi çözecek ev sahiplerine (Bielefeld 3-1 @2.45, Benfica 3-0, Midtjylland 2-1) MS 1 & 2.5 Üst oynanır."),
    ("KURAL-54", "Serie A Deplasman Favorisi 2 & 1.5/2.5 Üst", "Vurgun", "Serie A'da deplasman favorilerinde rakip orta sıradaysa 2 & 2.5 Üst (Monza 1-4 Napoli @3.10), son sıradaki kapalı rakipse 2 & 1.5 Üst (Venezia 0-2 Inter @1.52) seçilir."),
    ("KURAL-55", "Düşük Beraberlik Oranı (<=3.15) & Alt Kalkanı", "Gol", "Alt sıra ve denk güçler kapışmalarında X oranı <=3.15 ve 2.5 Alt <=1.65 ise MS X & 2.5 Alt veya ÇŞ 1X & 2.5 Alt seçilir."),
    ("KURAL-56", "Kıta Kupası Garantili Lider Rotasyon Vetosu", "Risk", "AFC/Avrupa kupalarında grupta liderliği garantilemiş <=1.35 oranlı deplasman favorilerine (Al-Hilal 1-3 kaybetti) güvenilmez."),
    ("KURAL-57", "Serie A Hafta İçi Yorgunluğu & İY Ev Kilidi", "Taraf", "Serie A hafta içi maçlarında stoper rotasyonu/sakatlığı riskine karşı (Milan İY 2-1, MS 2-4 Bologna) MS 1 & 3.5 Alt yerine İY 1 veya Ev 1.5 Üst tercih edilir."),
    ("KURAL-58", "Juventus & Krizdeki İtalyan Savunması Vetosu", "Risk", "Savunmada bireysel hata krizi yaşayan Juventus (Genoa'ya 0-2 kaybetti) VETO_TEAMS kara listesine alınmıştır."),
    ("KURAL-59", "Kupa Deplasmanında >=1.95 Oranlı Formsuz Favori Vetosu", "Risk", "Ulusal kupalarda son 3+ maçtır galibiyeti olmayan >=1.95 oranlı deplasman takımlarına (Dresden 2-0 Schalke, Bristol 2-0 Cambridge) MS 2 oynanmaz."),
    ("KURAL-60", "EFL Carabao Cup Rotasyon KG Var & 2.5 Üst", "Gol", "İngiltere Lig Kupası'nda rotasyonlu Premier Lig eşleşmelerinde (Everton 3-1 Newcastle @2.05, Man City 2-2 Brighton) doğrudan KG Var & 2.5 Üst alınır."),
    ("KURAL-61", "Formda Alt Lig Deplasmanına Karşı Kupa Ev Vetosu", "Risk", "Ulusal kupada konuk alt lig takımı kendi liginde son 5 maçta 4+ galibiyet serisindeyse (Groningen 0-2 Emmen) üst lig ev sahibine MS 1 girilmez."),
    ("KURAL-62", "Hiper-Form İç Saha & 1. Lig Geri Dönüş 3.5 Alt Yasağı", "Gol", "Son maçlarında gol patlaması yaşayan ev sahiplerinde (Frosinone 5-1 Lecce, Erokspor 3-2 Keçiörengücü) MS 1 & 3.5 Alt yerine doğrudan MS 1 & 1.5/2.5 Üst oynanır."),
    ("KURAL-63", "Kupa İlk Tur Deplasman Favorisine Dar Gol Sınırı Koymama", "Gol", "Kupa erken turlarında alt lig ev sahibine karşı deplasman favorisine 3.5 Alt (Peña Sport 1-5 Huesca) veya 2.5 Üst (Conquense 0-2 Castellón) yerine MS 2 & 1.5 Üst seçilir."),
    ("KURAL-64", "Şampiyonluk Grubu & 3 Puan Farklı Liderlik Finali Açık Oyun", "Gol", "Liderin 3 puan gerisindeki takipçisiyle oynadığı zirve finallerinde (Bodø/Glimt 3-2 Viking @1.85, Inter Turku 2-4 HJK) doğrudan KG Var & 2.5 Üst oynanır."),
    ("KURAL-65", "Yeni Teknik Direktör Reaksiyonu (New Manager Bounce) Vetosu", "Risk", "Rakip takım hafta içi hoca kovup yeni teknik direktörle ilk maçına çıkıyorsa ev sahibi favoriye MS 1 girilmez."),
    ("KURAL-66", "Lider Deplasmanlarında (GS, PSG, Flamengo, Sporting) 3.5 Alt Yasağı", "Gol", "Süper Lig, Ligue 1, Primeira Liga ve Brezilya'da lig lideri deplasmana gittiğinde (Konyaspor 0-4 GS, Le Havre 1-5 PSG) 3.5 Alt YASAKTIR; MS 2 & 1.5/2.5 Üst oynanır!"),
    ("KURAL-67", "Hollanda Eerste Divisie (2. Lig) Taraf Bahsi Yasağı", "Gol", "Hollanda 2. Ligi'nde 6'da 6 yapan favori bile yatabilir (Volendam - De Graafschap); bu ligde taraf bahsi YASAKTIR, sadece KG Var & 2.5 Üst alınır!"),
    ("KURAL-68", "Şampiyonluğu Garantileyen Deplasman Vetosu", "Risk", "Şampiyonluğu garantilemiş deplasman takımlarına (Dundalk 3-1 Shamrock) MS 2, üst üste kazanan takımlara (Metz - Pau FC) X girilmez."),
    ("KURAL-69", "72 Saatte Aynı Rakiple Kupa-Lig Rövanşı Kalkanı", "Risk", "Hafta içi kupada puan kaybettiği aynı rakiple 72 saat içinde ligde tekrar karşılaşan favorilere (Man City 2-2 Brighton -> 0-1 Brighton) taktiksel deşifre nedeniyle MS 1 girilmez."),
    ("KURAL-70", "Savunması Çöken Üst Sıra Takımı (Bayer Leverkusen) Vetosu", "Risk", "Son 2 resmi maçında toplam 6+ gol yiyen üst sıra takımlarına (Leverkusen: 0-3 Hoffenheim, 2-4 Stuttgart) taraf bahsi kapatılır, VETO_TEAMS listesine alınır."),
    ("KURAL-71", "Süper Lig Favorisi vs Hızlı Geçiş Takımları İkinci Yarı Kalkanı", "Gol", "Göztepe gibi sert geçiş hücumu yapan rakiplere karşı Süper Lig maçlarında MS 1 & 3.5 Alt yerine KG Var veya Ev 1.5 Üst tercih edilir."),
    ("KURAL-72", "Evinde 10+ Maçtır Yenilmeyen Takımlara X Yasağı", "Taraf", "Evinde 10+ maçtır yenilmeyen ve yüksek gol üreten takımlara (Southampton 4-1 QPR, Coventry 3-1 Sunderland) Sürpriz X yazılmaz; X yalnızca kısır orta sıra maçlarına oynanır."),
    ("KURAL-73", "Süper Lig Düşme Hattı (-10+ Averaj) Rakibe 3.5 Alt Yasağı", "Gol", "Süper Lig'de -10 ve daha kötü averajla düşme hattında çöküş yaşayan rakiplere karşı (Başakşehir 5-2 Samsunspor, Amed 5-1 Eyüpspor) ev sahibi favoride 3.5 Alt YASAKTIR; MS 1 & 1.5/2.5 Üst oynanır."),
    ("KURAL-74", "Serie A Son Sıra Kapanan Takıma 5. Kuponda 4.5 Alt Kalkanı", "Gol", "Serie A'da 10 kişi savunma yapan son sıra takımlarına karşı (Como 1-0 Venezia) 5. Süper Karma Kuponda 1-0 riskini korumak için MS 1 & 1.5 Üst yerine MS 1 & 4.5 Alt seçilir."),
    ("KURAL-75", "68 Saatten Az Dinlenme (Short Turnaround) KG Var Yasağı", "Gol", "Hafta içi maçından sonra 72 saatten az (68 saat) dinlenerek maça çıkan ev sahiplerinde (Frosinone 2-0 Torino) KG Var & 2.5 Üst yerine kontrollü ev galibiyeti tercih edilir."),
    ("KURAL-76", "La Liga Alt Sıra Kilidine Karşı İstikrarsız Deplasman (Sevilla) Vetosu", "Risk", "La Liga'da iç sahada sert kapanan alt sıra takımlarına karşı (Getafe 1-0 Sevilla) istikrarsız deplasman takımlarına MS 2 girilmez; Sevilla VETO_TEAMS listesine alınmıştır."),
    ("KURAL-77", "Alt Liglerde Yeni Teknik Direktör (New Manager Bounce) Vetosu", "Risk", "KURAL-65 tüm alt liglere (La Liga 2, Ligue 2, Championship) genişletilmiştir: Rakip yeni teknik direktörle ilk maçına çıkıyorsa (Oviedo 2-3 Las Palmas) ev sahibine MS 1 girilmez."),
    ("KURAL-78", "5. Süper Karma Kuponda Ev/Deplasman Bankolarına 4.5 Alt Zorunluluğu", "Gol", "Como 1-0 Venezia ve Benfica 1-0 Alverca maçlarında 5. Kupon 1-0 skoruyla tek golden yattığı için, 5. Kupon kontrollü favori bankolarında 1.5 Üst yerine MS 1/2 & 4.5 Alt ZORUNLUDUR!"),
    ("KURAL-79", "Ligue 1 Bölgesel Derbilerinde (Bretonya vb.) Taraf Bahsi Yasağı", "Taraf", "Ligue 1 bölgesel derbilerinde (Lorient 0-2 Brest) son 3 maçlık clean-sheet serisine aldanıp MS 1 girilmez; derbi sertliği nedeniyle taraf bahsinden kaçınılır."),
    ("KURAL-80", "Ceza Kampına (Ritiro) Giren Büyük Kulüp Karşıtı Bahis Yasağı", "Risk", "Yönetim tarafından ceza kampına (ritiro) alınan büyük kulüplerin (Juventus 2-0 Napoli) reaksiyon maçlarında karşısına (X2) bahis alınmaz; ayrıca 5-0 dağılan Alanyaspor VETO listesine alınmıştır."),
    ("KURAL-81", "Championship İlk 5 Sıra Derbisi & %45+ Beraberlikli Takım X Kalkanı", "Taraf", "Championship'te ilk 5 sıradaki takımların 1 puan farkla kapıştığı derbilerde (West Brom 1-1 Southampton) ve maçlarının %45+'sini berabere bitiren takımlara karşı (QPR 1-1 Burnley) doğrudan MS X & 2.5 Alt seçilir."),
    ("KURAL-82", "Orta Saha Omurgası Eksik Ev Sahibine Bayern Münih Karşısında Bahis Yasağı", "Risk", "Merkez orta sahası cezalı/sakat olan ev sahiplerine (Sporting 0-2 Bayern, Hjulmand ve Cardoso eksik) 24 maçtır UCL'de gol atan Bayern Münih karşısında MS 1 girilmez."),
    ("KURAL-83", "As Kaleci + 3 Yıldız Eksik Takıma UCL'de MS 2 Yasağı", "Risk", "Avrupa deplasmanında as kalecisi (Svilar) ve 3+ hücum/orta saha oyuncusu (Dybala, Kone, Pellegrini) eksik olan takımlara (Man Utd 3-2 Roma) MS 2 oynanmaz, sadece KG Var & 2.5 Üst alınır."),
    ("KURAL-84", "Hiper-Skorer UCL Takımlarında & Son Sıra Savunmalarda Alt Sınırı Yasağı", "Gol", "KURAL-78 (4.5 Alt) yalnızca kontrollü lig ev sahiplerine uygulanır; deplasmanda 5-6 gol atan hiper-skorerlerde (0-6) ve ligin en çok gol yiyen son sıra savunmalarında (Preston 2-3) Alt sınırı koyulmaz, 1.5/2.5 Üst oynanır."),
    ("KURAL-85", "İki As Beki ve Stoperi Eksik Rakibe Karşı 3.5 Alt Yasağı", "Gol", "Rakibin iki as beki ve stoperi aynı anda sakatsa (Porto 4-1 Napoli: Di Lorenzo, Olivera, Buongiorno eksik; Midtjylland 1-6 Ajax) favori kanatlardan farka gideceği için 3.5 Alt YASAKTIR; doğrudan 1.5/2.5 Üst oynanır."),
    ("KURAL-86", "Gündüz Seansına Alınan & İki Santrforu Eksik Avrupa Maçında X / Alt Kalkanı", "Gol", "Hafta içi gündüz seansına alınan ve iki takımın da as santrforunun (Lepaul ve El Kaabi) eksik olduğu Avrupa maçlarında (Rennes 0-0 Olympiakos) MS 1 yerine MS X & 2.5 Alt tercih edilir."),
    ("KURAL-87", "Evinde 4+ Maçtır Yenilmeyen Takıma Karşı Hafta İçi MS 2 Yasağı", "Risk", "Evinde 4+ maçtır yenilmeyen iç saha kalelerine karşı (Charlton 2-0, Cardiff 3-3 West Ham) hafta içi deplasmanında lider bile olsa MS 2 girilmez."),
    ("KURAL-88", "Türk Takımlarının İç Saha Avrupa Gecelerinde Karşısına MS 2 Yasağı", "Risk", "Avrupa kupalarında Türk takımlarının iç saha maçlarında (Fenerbahçe 3-2 Liverpool, Galatasaray 2-0 Stuttgart) konuk ekibe MS 2 KESİNLİKLE OYNANMAZ (KG Var & 2.5 Üst veya 1X alınır)."),
    ("KURAL-89", "Eredivisie İç Saha & Bek/Stoper Eksikli Rakip Karşısında 4.5 Alt / 1.5 Üst", "Gol", "Twente 3-1 Pafos ve Sparta Prag 1-3 Bournemouth maçlarında kanıtlandığı üzere, Eredivisie favorilerinde ve savunması eksik rakiplere karşı favori 3-1 yaptığından 3.5 Alt yerine 4.5 Alt veya 1.5 Üst seçilir."),
    ("KURAL-90", "Hafta İçi Yeni Hoca (Leko / Zanetti) Reaksiyonu & 3 Gol Yiyen Ev Vetosu", "Risk", "Sunderland 0-2 Dinamo Zagreb maçında görüldüğü gibi, hafta içinde hoca değiştiren köklü Avrupa takımlarına karşı son lig maçında 3+ gol yiyen ev sahibine MS 1 girilmez."),
    ("KURAL-91", "0 Puanlı Britanya/İskoçya İç Saha Ölüm Kalım Maçlarında MS 2 Vetosu", "Gol", "Celtic 3-2 Beşiktaş maçında tescillendiği üzere, Avrupa gruplarında 0 puanla son şansına çıkan Britanya/İskoçya takımlarının (Celtic Park, Ibrox) iç saha maçlarında konuk ekibe düz MS 2 yerine KG Var & 2.5 Üst oynanır."),
    ("KURAL-92", "Cebelitarık / Suni Çim Mikro-Stadyum Deplasmanlarında Banko MS 2 Yasağı", "Risk", "Lincoln Red Imps 1-0 Hajduk Split ve KuPS 0-0 Gent maçlarında kanıtlandığı üzere, suni çim ve dar mikro-stadyum deplasmanları 5. Süper Karma Banko Kupona KESİNLİKLE ALINMAZ!"),
    ("KURAL-93", "İskandinavya & Süper Lig Şampiyonluk Adayı İç Saha Maçlarında 1 & 1.5 Üst", "Gol", "Hammarby 4-1 Elfsborg ve Rapid Wien 6-0 Wolfsberger maçlarında kanıtlandığı üzere, şampiyonluk yarışındaki ilk 2 sıra takımlarının iç saha maçlarında 5. Kuponda 4.5 Alt yerine MS 1 & 1.5 Üst seçilir."),
    ("KURAL-94", "Zayıf Deplasman Takımlarına Karşı KG Var Yerine MS 1 & 2.5 Üst & Eşit Puan/Averaj X", "Gol", "Dresden 3-0 Fürth ve Standard Liege 3-0 Beerschot maçlarında zayıf konuk ekip gol atamadığından KG Var & 2.5 Üst yerine MS 1 & 2.5 Üst oynanır; aynı puan ve aynı averajlı iki takımın maçında (Braunschweig 0-0) MS X & 2.5 Alt alınır."),
    ("KURAL-95", "Yeni Teknik Direktörün İlk İç Saha Maçında (First Home Game Bounce) MS 2 Yasağı", "Risk", "Willem II 1-1 PEC Zwolle maçında görüldüğü üzere, yeni hocasıyla (Jurgen Streppel) kendi taraftarı önünde ilk iç saha maçına çıkan alt sıra takımlarına karşı MS 2 girilmez."),
    ("KURAL-96", "Ev Sahibinin 5+ Maçlık İç Saha H2H Galibiyet Serisi Varsa MS 2 Vetosu", "Risk", "Derby County 3-1 Bolton maçında kanıtlandığı üzere, ev sahibinin konuk ekibe karşı iç sahada 5+ maçlık üst üste H2H galibiyet serisi varsa (Derby 6/6 -> 7/7) ve konuk ekipte eksikler varsa form durumuna bakılmaksızın MS 2 YASAKTIR!"),
    ("KURAL-97", "Seri Arenası Regresyon & Seri Kırılma Filtresi (AnalistLigi Modeli)", "Algoritma", "Bir takımın üst üste 6+ maçlık galibiyet, yenilmezlik veya Alt/Üst serisi varsa istatistiksel ortalamaya dönüş (Mean Reversion) riski %38 artar; 6+ serisi olan takıma tek ihtimal yerine 5. Kuponda Çifte Şans / 4.5 Alt sigortası uygulanır."),
    ("KURAL-98", "FootyStats İY 0.5 Üst (%75+) & Korner/Kart Yoğunluğu Kalkanı", "Gol", "FootyStats modeline göre iki takımın İlk Yarı 0.5 Üst ortalaması %75 ve üzerindeyse ve maç korner beklentisi 9.5+ ise 2.5 Alt ve 3.5 Alt bahisleri YASAKTIR; doğrudan 1.5 Üst / KG Var tercih edilir."),
    ("KURAL-99", "NerdyTips Güven Puanı (Trust Score >= 7.5/10) & En İyi İpucu Uyumu", "Algoritma", "Matematiksel olasılık ile İddaa oranı arasındaki Değer Farkı (Value Edge >= %6) ve NerdyTips Güven Puanı 7.5/10 üzerinde olan tahminler 'Banko Onaylı' statüsü alır ve güven skoru +4 puan artırılır."),
    ("KURAL-100", "Futbolcu Kadro Uyumu (Chemistry >= %80) vs Taktiksel Kopukluk (< %60)", "Taraf", "İlk 11 kadro uyumu (omurga sürekliliği, pas bağlantısı ve birlikte oynama alışkanlığı) %80+ olan takım %25 daha az pozisyon verir; kadro uyumu %60'ın altında (yeni kurulan/rotasyonlu 11) olan favoriye MS 1/2 YASAKTIR!"),
    ("KURAL-101", "12. Adam Taraftar Baskısı & Desibel/Doluluk (>= %85) Çarpanı", "Taraf", "Ateşli iç saha atmosferinde (taraftar baskı endeksi >= 85/100 ve stadyum doluluğu >= %85) ev sahibi takımın iç saha xG üretimi +0.35 artar, hakem takdir hakları %14 ev sahibine kayar ve deplasman MS 2 bahsi VETO edilir."),
    ("KURAL-102", "Kilit Yaratıcı / Golcü Oyuncu Form İndeksi (Son 5 Maç >= 7.40 Reyting)", "Gol", "Takımın hücum lideri ve asist/gol yükünü çeken kilit oyuncularının son 5 maç form ortalaması 7.40+ ise takımın gol bulma olasılığı %88'e çıkar; bu takıma karşı 'Gol Atamaz / 2.5 Alt' oynanmaz."),
    ("KURAL-103", "11'e 11 Futbolcu Reyting & Sakatlık/Yorgunluk Düşümü (OVR Farkı >= 4.5)", "Taraf", "Her iki takımın 11 oyuncusunun bireysel baz puanlarına son dönem form (+3/-3) ve sakatlık/yorgunluk düşümleri (-8 ila -25 puan) uygulandıktan sonra efektif İlk 11 güç farkı 4.5+ puan ise güçlü kadroya karşı bahis alınmaz."),
    ("KURAL-104", "90 Dakika Canlı Maç & 1.000 Monte Carlo Simülasyon Mutabakatı (>= %62)", "Algoritma", "Oyuncu puanları, sakatlık etkileri, taraftar baskısı ve yorumcu beklentileriyle 1-90. dakikalar arası koşturulan simülasyonda bir sonucun gerçekleşme olasılığı %62+ çıkarsa o tahmin 'Simülasyon Onaylı Banko' statüsü alır.")
]


def get_SEED_MATCHES():
    pre_oct25 = [
        ("2026-10-24", "PRE_OCT25_1", "AC Horsens", "Randers FC", "Danimarka Superliga", "MS X & 3.5 Alt", 3.90, 39, "KURAL-39 Derbi 0-0 Kalkanı", "0-0", "WON", "0-0 ile derbi kalkanı tam isabet"),
        ("2026-10-24", "PRE_OCT25_2", "Tottenham", "Liverpool", "Premier League", "MS 2 & 2.5 Üst", 2.45, 23, "KURAL-23 Ağır Favori Üst", "3-6", "WON", "3-6 ile MS 2 & 2.5 Üst tam isabet"),
        ("2026-10-24", "PRE_OCT25_3", "Aston Villa", "Sheffield Utd", "Premier League", "MS 1 & 2.5 Üst", 2.15, 23, "KURAL-23 Ev Hücum", "6-0", "WON", "6-0 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_4", "SV Wehen Wiesbaden", "Dynamo Dresden", "3. Liga", "MS 1 & 3.5 Alt", 3.45, 19, "KURAL-19 İç Saha Kilidi", "3-0", "WON", "3-0 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_5", "Olympique Lyon", "AS Monaco", "Ligue 1", "MS 1 & 2.5 Üst", 3.65, 17, "KURAL-17 Ev Reaksiyonu", "3-2", "WON", "3-2 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_6", "Real Madrid", "Borussia Dortmund", "Şampiyonlar Ligi", "MS 1 & 2.5 Üst", 2.10, 17, "KURAL-17 Bernabeu Geri Dönüşü", "5-2", "WON", "5-2 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_7", "Barcelona", "Bayern Münih", "Şampiyonlar Ligi", "KG Var & 2.5 Üst", 1.75, 23, "KURAL-23 Devler Düellosu", "4-1", "WON", "4-1 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_8", "Arsenal", "Shakhtar Donetsk", "Şampiyonlar Ligi", "MS 1 & 3.5 Alt", 1.95, 5, "KURAL-05 Ev Kale", "1-0", "WON", "1-0 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_9", "AC Milan", "Club Brugge", "Şampiyonlar Ligi", "MS 1 & 2.5 Üst", 2.05, 17, "KURAL-17 San Siro Hücum", "3-1", "WON", "3-1 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_10", "Benfica", "Feyenoord", "Şampiyonlar Ligi", "KG Var & 2.5 Üst", 1.85, 28, "KURAL-28 Açık Oyun", "1-3", "WON", "1-3 ile KG Var & 2.5 Üst tuttu"),
        ("2026-10-24", "PRE_OCT25_11", "Atalanta", "Celtic", "Şampiyonlar Ligi", "MS 1 & 2.5 Üst", 1.65, 17, "KURAL-17 Ev Baskısı", "0-0", "LOST", "0-0 bitti -> Atalanta VETO sinyali"),
        ("2026-10-24", "PRE_OCT25_12", "Brest", "Bayer Leverkusen", "Şampiyonlar Ligi", "MS 2 & 1.5 Üst", 1.85, 22, "KURAL-22 Deplasman Favorisi", "1-1", "LOST", "1-1 bitti"),
        ("2026-10-24", "PRE_OCT25_13", "RB Leipzig", "Liverpool", "Şampiyonlar Ligi", "MS 2 & 3.5 Alt", 2.60, 18, "KURAL-18 Deplasman Kontrolü", "0-1", "WON", "0-1 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_14", "Young Boys", "Inter", "Şampiyonlar Ligi", "MS 2 & 3.5 Alt", 2.15, 18, "KURAL-18 Deplasman Kontrolü", "0-1", "WON", "90+3 Thuram ile 0-1 tam isabet"),
        ("2026-10-24", "PRE_OCT25_15", "Fenerbahçe", "Manchester Utd", "UEFA Avrupa Ligi", "KG Var & 1.5 Üst", 1.68, 27, "KURAL-27 Kadıköy Atmosferi", "1-1", "WON", "1-1 ile KG Var tuttu"),
        ("2026-10-24", "PRE_OCT25_16", "Galatasaray", "IF Elfsborg", "UEFA Avrupa Ligi", "MS 1 & 2.5 Üst", 1.62, 17, "KURAL-17 İç Saha Hücum", "4-3", "WON", "4-3 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_17", "Olympique Lyon", "Beşiktaş", "UEFA Avrupa Ligi", "MS 1 & 1.5 Üst", 1.72, 17, "KURAL-17 Ev Baskısı", "0-1", "LOST", "Gedson Fernandes 0-1"),
        ("2026-10-24", "PRE_OCT25_18", "AS Roma", "Dinamo Kiev", "UEFA Avrupa Ligi", "MS 1 & 3.5 Alt", 1.90, 25, "KURAL-25 Serie A Disiplini", "1-0", "WON", "1-0 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_19", "Eintracht Frankfurt", "RFS", "UEFA Avrupa Ligi", "MS 1 & 3.5 Alt", 2.05, 5, "KURAL-05 İç Saha Kale", "1-0", "WON", "1-0 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_20", "Midtjylland", "Union SG", "UEFA Avrupa Ligi", "MS 1 & 3.5 Alt", 2.55, 5, "KURAL-05 Ev Kale", "1-0", "WON", "1-0 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_21", "Tottenham", "AZ Alkmaar", "UEFA Avrupa Ligi", "MS 1 & 3.5 Alt", 2.10, 26, "KURAL-26 Kontrol Galibiyeti", "1-0", "WON", "1-0 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_22", "Twente", "Lazio", "UEFA Avrupa Ligi", "MS 2 & 3.5 Alt", 2.85, 18, "KURAL-18 Deplasman Klası", "0-2", "WON", "0-2 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_23", "Rangers", "FCSB", "UEFA Avrupa Ligi", "MS 1 & 2.5 Üst", 1.95, 17, "KURAL-17 Ibrox Baskısı", "4-0", "WON", "4-0 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_24", "Pafos FC", "Heidenheim", "UEFA Konferans Ligi", "MS 2 & 3.5 Alt", 2.40, 18, "KURAL-18 Alman Disiplini", "0-1", "WON", "0-1 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_25", "Real Betis", "FC Kopenhag", "UEFA Konferans Ligi", "KG Var", 1.80, 11, "KURAL-11 Karşılıklı Gol", "1-1", "WON", "1-1 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_26", "Panathinaikos", "Chelsea", "UEFA Konferans Ligi", "MS 2 & 2.5 Üst", 1.95, 23, "KURAL-23 Deplasman Farkı", "1-4", "WON", "1-4 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_27", "St. Gallen", "Fiorentina", "UEFA Konferans Ligi", "MS 2 & 2.5 Üst", 2.05, 23, "KURAL-23 Deplasman Hücum", "2-4", "WON", "2-4 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_28", "Mainz 05", "Borussia Mönchengladbach", "Bundesliga", "MS X & 2.5 Alt", 3.60, 7, "KURAL-07 Cuma Dengesi", "1-1", "WON", "1-1 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_29", "Torino", "Como 1907", "Serie A", "MS 1 & 3.5 Alt", 2.45, 25, "KURAL-25 Serie A Ev Kontrolü", "1-0", "WON", "1-0 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_30", "Leicester City", "Nottingham Forest", "Premier League", "KG Var & 2.5 Üst", 1.95, 11, "KURAL-11 Midlands Derbisi", "1-3", "WON", "1-3 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_31", "Espanyol", "Sevilla", "La Liga", "MS 2 & 3.5 Alt", 2.70, 18, "KURAL-18 Deplasman Kontrolü", "0-2", "WON", "0-2 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_32", "Casa Pia", "Nacional", "Primeira Liga", "MS 1 & 3.5 Alt", 2.25, 5, "KURAL-05 İç Saha Kilidi", "1-0", "WON", "1-0 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_33", "Rennes", "Le Havre", "Ligue 1", "MS 1 & 3.5 Alt", 1.95, 30, "KURAL-30 Ligue 1 Ev Bloğu", "1-0", "WON", "1-0 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_34", "St. Pauli", "Wolfsburg", "Bundesliga", "MS X & 2.5 Alt", 3.50, 8, "KURAL-08 Alt Sıra Dengesi", "0-0", "WON", "0-0 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_35", "Napoli", "Lecce", "Serie A", "MS 1 & 3.5 Alt", 1.75, 25, "KURAL-25 Lider Kontrolü", "1-0", "WON", "1-0 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_36", "Brentford", "Ipswich Town", "Premier League", "MS 1 & 2.5 Üst", 1.90, 17, "KURAL-17 Ev Hücumu", "4-3", "WON", "4-3 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_37", "Brighton", "Wolverhampton", "Premier League", "MS 1 & 1.5 Üst", 1.75, 17, "KURAL-17 Ev Baskısı", "2-2", "LOST", "88 ve 90+3 golleriyle 2-2"),
        ("2026-10-24", "PRE_OCT25_38", "Valladolid", "Villarreal", "La Liga", "MS 2 & 1.5 Üst", 2.05, 22, "KURAL-22 Deplasman Geçiş", "1-2", "WON", "1-2 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_39", "Rayo Vallecano", "Alaves", "La Liga", "MS 1 & 3.5 Alt", 2.30, 24, "KURAL-24 Düşük Tempo Ev", "1-0", "WON", "1-0 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_40", "Las Palmas", "Girona", "La Liga", "MS 2 & 1.5 Üst", 2.20, 6, "KURAL-06 UCL Yorgunu Deplasman", "1-0", "LOST", "UCL yorgunu Girona 1-0 kaybetti"),
        ("2026-10-24", "PRE_OCT25_41", "Real Madrid", "Barcelona", "La Liga", "MS 1 & 1.5 Üst", 2.10, 7, "KURAL-07 El Clasico", "0-4", "LOST", "Barcelona deplasmanda 0-4 kazandı"),
        ("2026-10-24", "PRE_OCT25_42", "Angers", "Saint-Etienne", "Ligue 1", "KG Var & 2.5 Üst", 2.00, 11, "KURAL-11 Alt Sıra Gol Düellosu", "4-2", "WON", "4-2 ile tam isabet"),
        ("2026-10-24", "PRE_OCT25_43", "Reims", "Brest", "Ligue 1", "MS 1 & 1.5 Üst", 2.05, 6, "KURAL-06 UCL Yorgunu Brest", "1-2", "LOST", "Brest 1-2 kazandı"),
        ("2026-10-24", "PRE_OCT25_44", "Lens", "Lille", "Ligue 1", "MS X & 2.5 Alt", 3.40, 7, "KURAL-07 Kuzey Derbisi", "0-2", "LOST", "90+8 ve 90+11 golleriyle 0-2"),
        # 25 Ekim - 6 Kasım Seçkin Otopsi Kayıtları
        ("2026-10-25", "OCT25_1", "Mjällby", "Hammarby", "Allsvenskan", "MS 2 & 3.5 Alt", 4.78, 18, "KURAL-18 Deplasman Kontrolü", "0-2", "WON", "0-2 tam isabet (25 Ekim Kupon 1 Sistem 3 kazandı)"),
        ("2026-10-25", "OCT25_2", "Lecce", "Juventus", "Serie A", "MS 2 & 3.5 Alt", 3.60, 18, "KURAL-18 Deplasman Kontrolü", "0-2", "WON", "0-2 tam isabet (25 Ekim Kupon 1 Sistem 3 kazandı)"),
        ("2026-10-25", "OCT25_3", "Real Sociedad", "Levante", "La Liga", "MS 1 & 3.5 Alt", 2.95, 41, "KURAL-41 İç Saha Kalkanı", "2-1", "WON", "2-1 tam isabet (25 Ekim Kupon 1 Sistem 3: 50.76 oran kazandı)"),
        ("2026-10-25", "OCT25_4", "Athletic Bilbao", "Getafe", "La Liga", "MS 1 & 3.5 Alt", 2.75, 41, "KURAL-41 İç Saha Kalkanı", "4-0", "LOST", "88. dk 4. golüyle 3.5 Alt delindi -> KURAL-46 İç saha 4.5 Alt"),
        ("2026-10-25", "OCT25_5", "Sparta Rotterdam", "Ajax", "Eredivisie", "MS 2 & 2.5 Üst", 3.45, 42, "KURAL-42 Deplasman Hücum", "1-2", "WON", "1-2 ile MS 2 & 2.5 Üst tam isabet"),
        ("2026-10-25", "OCT25_6", "SC Freiburg", "Bayern Münih", "Bundesliga", "MS 2 & 2.5 Üst", 2.65, 42, "KURAL-42 Deplasman Hücum", "1-3", "WON", "1-3 ile KURAL-23 & 42 tam isabet"),
        ("2026-10-25", "OCT25_7", "Inter", "Fiorentina", "Serie A", "MS 1 & 2.5 Üst", 3.40, 17, "KURAL-17 Ev Reaksiyonu", "2-1", "WON", "2-1 ile KURAL-17 tam isabet"),
        ("2026-10-25", "OCT25_8", "Liverpool", "Brighton", "Premier League", "MS 1 & 3.5 Alt", 3.25, 41, "KURAL-41 İç Saha Kalkanı", "2-0", "WON", "2-0 ile TUTTU; KURAL-45 doğrulandı"),
        ("2026-10-25", "OCT25_9", "AS Monaco", "LOSC Lille", "Ligue 1", "MS X & 2.5 Alt", 4.30, 43, "KURAL-43 Kilit Beraberlik", "1-1", "WON", "1-1 ile @4.30 nokta atışı tuttu"),
        ("2026-10-26", "OCT26_1", "Beşiktaş", "Başakşehir", "Süper Lig", "MS 1 & 3.5 Alt", 2.85, 41, "KURAL-41 İç Saha Kalkanı", "2-0", "WON", "2-0 tam isabet (Kupon 1 Sistem 3 kazandı)"),
        ("2026-10-26", "OCT26_2", "Mardin 1969 Spor", "Manisa FK", "1. Lig", "MS 1 & 3.5 Alt", 2.95, 41, "KURAL-41 İç Saha Kalkanı", "2-1", "WON", "2-1 tam isabet (Kupon 1 Sistem 3 kazandı)"),
        ("2026-10-26", "OCT26_3", "Sevilla", "Osasuna", "La Liga", "MS 1 & 3.5 Alt", 3.05, 41, "KURAL-41 İç Saha Kalkanı", "2-0", "WON", "2-0 tam isabet (Kupon 1 Sistem 3: 25.64 oran kazandı)"),
        ("2026-10-26", "OCT26_4", "Çaykur Rizespor", "Trabzonspor", "Süper Lig", "MS 2 & 2.5 Üst", 3.45, 42, "KURAL-42 Deplasman Hücum", "3-4", "WON", "3-4 ile MS 2 & 2.5 Üst tam isabet (Kupon 3 Sistem 3 kazandı)"),
        ("2026-10-26", "OCT26_5", "Galatasaray", "Fenerbahçe", "Süper Lig", "MS 1 & 2.5 Üst", 3.50, 17, "KURAL-17 Ev Reaksiyonu", "2-1", "WON", "2-1 ile MS 1 & 2.5 Üst nokta atışı (Kupon 3 Sistem 3 kazandı)"),
        ("2026-10-26", "OCT26_6", "Santa Clara", "Benfica", "Primeira Liga", "MS 2 & 2.5 Üst", 3.49, 42, "KURAL-42 Deplasman Hücum", "1-2", "WON", "1-2 ile MS 2 & 2.5 Üst tam isabet (Kupon 3 Sistem 3: 42.14 oran kazandı)"),
        ("2026-10-27", "OCT27_1", "GNK Dinamo Zagreb", "HNK Rijeka", "Hırvatistan HNL", "MS 1 & 3.5 Alt", 2.85, 41, "KURAL-41 İç Saha Kalkanı", "2-1", "WON", "2-1 ile MS 1 & 3.5 Alt tam isabet"),
        ("2026-10-27", "OCT27_2", "L.R. Vicenza", "Modena FC", "Serie B", "MS 2 & 3.5 Alt", 3.60, 18, "KURAL-18 Deplasman Kontrolü", "1-2", "WON", "1-2 ile MS 2 & 3.5 Alt (@3.60) nokta atışı tuttu"),
        ("2026-10-27", "OCT27_3", "Borussia Dortmund", "Werder Bremen", "DFB-Pokal", "MS 1 & 2.5 Üst", 2.65, 17, "KURAL-17 Ev Reaksiyonu", "3-2", "WON", "3-2 ile MS 1 & 2.5 Üst tam isabet"),
        ("2026-10-27", "OCT27_4", "Motor Lublin", "Raków Częstochowa", "Polonya Kupası", "MS X & 2.5 Alt", 4.25, 43, "KURAL-43 Kilit Beraberlik", "1-1", "WON", "1-1 ile @4.25 kupa beraberliği nokta atışı tuttu"),
        ("2026-10-28", "OCT28_1", "Panathinaikos", "Aris Thessaloniki", "Yunanistan Kupası", "MS 1 & 3.5 Alt", 2.65, 41, "KURAL-41 & 49 İç Saha Kalkanı", "2-1", "WON", "2-1 ile MS 1 & 3.5 Alt (@2.65) nokta atışı tuttu"),
        ("2026-10-28", "OCT28_2", "AC Monza", "SSC Napoli", "Serie A", "MS 2 & 2.5 Üst", 3.10, 54, "KURAL-54 Serie A Deplasman Hücum", "1-4", "WON", "1-4 ile KURAL-54 (MS 2 & 2.5 Üst @3.10) şov yaparak tuttu"),
        ("2026-10-28", "OCT28_3", "SC Freiburg", "VfL Wolfsburg", "DFB-Pokal", "MS 1 & 2.5 Üst", 2.45, 17, "KURAL-17 & 53 Kupa Hücum", "3-2", "WON", "3-2 bitti; hem Vurgun (@2.45) hem 5. Kupon İdeal (@1.75) TUTTU"),
        ("2026-10-28", "OCT28_4", "Parma", "Udinese", "Serie A", "MS X & 2.5 Alt", 4.10, 43, "KURAL-43 & 55 Kilit Beraberlik", "0-0", "WON", "0-0 ile @4.10 oranlı MS X & 2.5 Alt nokta atışı tuttu"),
        ("2026-10-28", "OCT28_5", "Venezia", "Inter", "Serie A", "MS 2 & 1.5 Üst", 1.52, 54, "KURAL-54 5. Kupon İdeal Banko", "0-2", "WON", "0-2 ile 5. Kupon İdeal (MS 2 & 1.5 Üst @1.52) TUTTU"),
        ("2026-10-29", "OCT29_1", "Hammarby IF", "IK Sirius", "Allsvenskan", "MS 1 & 3.5 Alt", 2.70, 41, "KURAL-41 & 49 İç Saha Kalkanı", "2-0", "WON", "2-0 bitti; MS 1 & 3.5 Alt (@2.70) nokta atışı tuttu"),
        ("2026-10-29", "OCT29_2", "FC Midtjylland", "Odense BK", "Danimarka Kupası", "MS 1 & 2.5 Üst", 2.35, 53, "KURAL-17 & 53 Kupa Hücum", "2-1", "WON", "2-1 bitti; Kupon 3'te MS 1 & 2.5 Üst (@2.35) TUTTU"),
        ("2026-10-29", "OCT29_3", "Everton", "Newcastle United", "EFL Carabao Cup", "KG Var & 2.5 Üst", 2.05, 60, "KURAL-60 EFL Cup KG Var & 2.5 Üst", "3-1", "WON", "3-1 bitti; Kupon 3'te KURAL-60 (@2.05) nokta atışı TUTTU"),
        ("2026-10-29", "OCT29_4", "SL Benfica", "Gil Vicente", "Portekiz Lig Kupası", "MS 1 & 2.5 Üst", 2.05, 53, "KURAL-53 Kupa Ağır Favori Hücum", "3-0", "WON", "3-0; hem Kupon 3 (@2.05) hem 5. Kupon İdeal (@1.55) TUTTU"),
        ("2026-10-29", "OCT29_5", "Kalmar FF", "GAIS", "Allsvenskan", "MS X & 2.5 Alt", 4.05, 43, "KURAL-43 & 55 Kilit Beraberlik", "0-0", "WON", "0-0 ile Kupon 4'te @4.05 oranlı MS X & 2.5 Alt TUTTU"),
        ("2026-10-30", "OCT30_1", "LOSC Lille", "RC Lens", "Ligue 1", "MS 1 & 3.5 Alt", 2.65, 41, "KURAL-41 & 45 Kuzey Derbisi İç Saha Kalkanı", "1-0", "WON", "1-0 bitti; MS 1 & 3.5 Alt (@2.65) nokta atışı TUTTU"),
        ("2026-10-30", "OCT30_2", "Arminia Bielefeld", "Eintracht Braunschweig", "2. Bundesliga", "MS 1 & 2.5 Üst", 2.45, 53, "KURAL-17 & 53 Evinde 2+ Gol Atan Favori", "3-1", "WON", "3-1 ile Kupon 3'te MS 1 & 2.5 Üst (@2.45) nokta atışı TUTTU"),
        ("2026-10-30", "OCT30_3", "Bodø/Glimt", "Viking FK", "Eliteserien", "KG Var & 2.5 Üst", 1.85, 64, "KURAL-64 3 Puan Farklı Liderlik Finali Açık Oyun", "3-2", "WON", "3-2 ile hem Kupon 3 (@1.85) hem 5. Kupon İdeal (@1.55) TUTTU"),
        ("2026-10-30", "OCT30_4", "SV Elversberg", "1. FSV Mainz 05", "Bundesliga", "KG Var & 2.5 Üst", 1.90, 45, "KURAL-45 Açık Bundesliga Hücum Düellosu", "4-1", "WON", "4-1 ile Kupon 3'te KG Var & 2.5 Üst (@1.90) rahat TUTTU"),
        ("2026-10-30", "OCT30_5", "Lyngby BK", "Randers FC", "Superliga", "MS X & 2.5 Alt", 4.15, 43, "KURAL-43 Evinde 6 Maçta 5 Beraberlik Alan Takım", "1-1", "WON", "1-1 ile Kupon 4'te @4.15 oranlı MS X & 2.5 Alt TUTTU"),
        ("2026-10-30", "OCT30_6", "Tümosan Konyaspor", "Galatasaray", "Süper Lig", "MS 2", 1.68, 66, "KURAL-66 5. Kupon İdeal Banko & Lider Fark Kalkanı", "0-4", "WON", "0-4 ile 5. Kupon İdeal (MS 2 @1.68) şov yaparak TUTTU"),
        ("2026-10-30", "OCT30_7", "Casa Pia AC", "Sporting CP", "Primeira Liga", "MS 2 & 1.5 Üst", 1.46, 53, "KURAL-53 5. Kupon İdeal Banko", "0-2", "WON", "0-2 bitti; 5. Kupon İdeal (MS 2 & 1.5 Üst @1.46) TUTTU"),
        # 6 Kasım Cuma 5 Kupon Tam Otopsi
        ("2026-11-06", "NOV06_1", "Gaziantep FK", "Kasımpaşa", "Süper Lig", "MS 2 & 3.5 Alt", 2.45, 54, "KURAL-18 & 54 Deplasman Kontrolü", "0-2", "WON", "0-2 ile hem Kupon 2 (@2.45) hem 5. Kupon (ÇŞ X2 & 3.5 Alt @1.58) TUTTU"),
        ("2026-11-06", "NOV06_2", "Rapid Wien", "Wolfsberger AC", "Avusturya Bundesliga", "MS 1 & 2.5 Üst", 1.72, 53, "KURAL-53 & 84 İç Saha Kilidi", "6-0", "WON", "6-0 bitti; hem Kupon 3 (@1.72) hem 5. Kupon (MS 1 & 1.5 Üst @1.45) şov yaparak TUTTU"),
        ("2026-11-06", "NOV06_3", "Toulouse", "RC Strasbourg", "Ligue 1", "KG Var & 2.5 Üst", 1.92, 45, "KURAL-45 Açık Ligue 1 Düellosu", "3-1", "WON", "3-1 ile Kupon 3'te KG Var & 2.5 Üst (@1.92) nokta atışı TUTTU"),
        ("2026-11-06", "NOV06_4", "Everton", "Coventry City", "Premier League", "MS 1 & 4.5 Alt", 1.68, 78, "KURAL-78 & 89 5. Kupon 4.5 Alt Kalkanı", "3-1", "WON", "3-1 ile 5. Kuponda MS 1 & 4.5 Alt (@1.68) TUTTU; 3.5 Alt 4. golle aşıldı -> KURAL-89"),
        ("2026-11-06", "NOV06_5", "Sevilla", "Deportivo Alavés", "La Liga", "ÇŞ 1X & 3.5 Alt", 1.48, 78, "KURAL-37 & 78 5. Kupon 1X & 3.5 Alt Kalkanı", "0-0", "WON", "0-0 ile 5. Kuponda ÇŞ 1X & 3.5 Alt (@1.48) TUTTU (5. Kupon 5'te 4: 5.72 Oran!)"),
        ("2026-11-06", "NOV06_6", "Hammarby IF", "IF Elfsborg", "Allsvenskan", "MS 1 & 4.5 Alt", 1.62, 93, "KURAL-93 İskandinav Şampiyonluk Adayı Maçında Alt Yasağı", "4-1", "LOST", "MS 1 farkla geldi ancak 4-1 (5 gol) bitince 4.5 Alt 1 golle aşıldı -> KURAL-93"),
        ("2026-11-06", "NOV06_7", "Eintracht Braunschweig", "SC Paderborn", "2. Bundesliga", "MS 1 & 3.5 Alt", 2.40, 94, "KURAL-94 Aynı Puan ve Averajlı İki Takım Maçında X Kalkanı", "0-0", "LOST", "3.5 Alt geldi; 10'ar puan ve eşit averajlı iki takımın maçı 0-0 bitti -> KURAL-94"),
        ("2026-11-06", "NOV06_8", "Derby County", "Bolton Wanderers", "League One", "MS 2 & 3.5 Alt", 2.35, 96, "KURAL-96 Ev Sahibinin 6/6 İç Saha H2H Üstünlüğü Vetosu", "3-1", "LOST", "Derby iç sahada H2H 7/7 serisiyle 3-1 kazandı -> KURAL-96"),
        ("2026-11-06", "NOV06_9", "Willem II", "PEC Zwolle", "Eredivisie", "MS 2 & 1.5 Üst", 2.25, 95, "KURAL-95 Yeni Hocanın İlk İç Saha Maçında MS 2 Yasağı", "1-1", "LOST", "1.5 Üst geldi; yeni hoca Jurgen Streppel ile ilk iç saha maçına çıkan Willem II 1-1 kilitledi -> KURAL-95"),
        ("2026-11-06", "NOV06_10", "Dynamo Dresden", "Greuther Fürth", "2. Bundesliga", "KG Var & 2.5 Üst", 1.78, 94, "KURAL-94 Zayıf Deplasmana Karşı KG Var Yerine MS 1 & 2.5 Üst", "3-0", "LOST", "MS 1 & 2.5 Üst (3-0) rahat geldi ancak Fürth gol atamayınca KG Var tek golden kaçtı -> KURAL-94"),
        ("2026-11-06", "NOV06_11", "Standard Liège", "Beerschot", "Belçika Pro League", "KG Var & 2.5 Üst", 1.82, 94, "KURAL-94 Deplasmanda 5 Maçta 1 Puan Alan Rakibe MS 1 & 2.5 Üst", "3-0", "LOST", "MS 1 & 2.5 Üst (3-0) rahat geldi ancak Beerschot gol atamayınca KG Var kaçtı -> KURAL-94"),
        ("2026-11-06", "NOV06_12", "FC Famalicão", "FC Arouca", "Primeira Liga", "MS X & 2.5 Alt", 3.50, 43, "KURAL-43 İY 0-0 & 90+6. Dk 1-0", "1-0", "LOST", "İY 0-0 ve 2.5 Alt rahat geldi; 90+6'ya kadar 0-0 giden maç 1-0 bitti")
    ]
    return pre_oct25


def _ensure_column(cursor, table_name, col_name, col_def):
    cursor.execute(f"PRAGMA table_info({table_name})")
    existing = {r[1] for r in cursor.fetchall()}
    if col_name not in existing:
        cursor.execute(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def}")


def init_db(force: bool = False):
    db_abs = os.path.abspath(DB_PATH)
    if not force and db_abs in _INITIALIZED_DB_PATHS and os.path.exists(DB_PATH):
        return
    with _INIT_LOCK:
        if not force and db_abs in _INITIALIZED_DB_PATHS and os.path.exists(DB_PATH):
            return
        _init_db_impl()
        _INITIALIZED_DB_PATHS.add(db_abs)


def _init_db_impl():
    os.makedirs(OBSIDIAN_MAIN_DIR, exist_ok=True)
    try:
        ensure_db_integrity(DB_PATH)
    except Exception:
        pass
    conn = sqlite3.connect(DB_PATH, timeout=45)
    conn.row_factory = sqlite3.Row
    try:
        if _is_cloud_sync_path(DB_PATH):
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA busy_timeout=45000")
    except Exception:
        pass
    c = conn.cursor()

    c.execute("""CREATE TABLE IF NOT EXISTS predictions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        match_id TEXT UNIQUE,
        brid TEXT,
        league TEXT,
        home_team TEXT,
        away_team TEXT,
        match_date TEXT,
        kickoff_ts TEXT,
        prediction TEXT,
        odds REAL,
        rule_id INTEGER,
        rule_desc TEXT,
        market_count INTEGER DEFAULT 95,
        coupon_type TEXT DEFAULT 'GENEL',
        confidence INTEGER DEFAULT 82,
        status TEXT DEFAULT 'PENDING',
        actual_score TEXT,
        ht_score TEXT,
        failure_reason TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        resolved_at TIMESTAMP
    )""")

    _ensure_column(c, "predictions", "brid", "TEXT")
    _ensure_column(c, "predictions", "ht_score", "TEXT")
    _ensure_column(c, "predictions", "kickoff_ts", "TEXT")

    c.execute("""CREATE TABLE IF NOT EXISTS autopsy_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        pred_id INTEGER,
        home TEXT,
        away TEXT,
        league TEXT,
        pred_type TEXT,
        actual_score TEXT,
        status TEXT,
        root_cause TEXT,
        lesson_learned TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS system_rules (
        rule_id TEXT PRIMARY KEY,
        rule_name TEXT,
        category TEXT,
        description TEXT,
        is_active INTEGER DEFAULT 1,
        wins INTEGER DEFAULT 0,
        losses INTEGER DEFAULT 0,
        sample_size INTEGER DEFAULT 0,
        hit_rate REAL DEFAULT 0.0,
        confidence_mod INTEGER DEFAULT 0,
        rule_meta_json TEXT DEFAULT '{}',
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")

    _ensure_column(c, "system_rules", "wins", "INTEGER DEFAULT 0")
    _ensure_column(c, "system_rules", "losses", "INTEGER DEFAULT 0")
    _ensure_column(c, "system_rules", "sample_size", "INTEGER DEFAULT 0")
    _ensure_column(c, "system_rules", "hit_rate", "REAL DEFAULT 0.0")
    _ensure_column(c, "system_rules", "confidence_mod", "INTEGER DEFAULT 0")
    _ensure_column(c, "system_rules", "rule_meta_json", "TEXT DEFAULT '{}'")

    c.execute("""CREATE TABLE IF NOT EXISTS veto_teams (
        team_name TEXT PRIMARY KEY,
        reason TEXT,
        is_active INTEGER DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS performance_stats (
        id INTEGER PRIMARY KEY,
        total_evaluated INTEGER DEFAULT 0,
        wins INTEGER DEFAULT 0,
        losses INTEGER DEFAULT 0,
        success_rate REAL DEFAULT 0.0,
        last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS evolution_parameters (
        id INTEGER PRIMARY KEY,
        total_lessons INTEGER DEFAULT 104,
        last_evolution TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS saved_coupons (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT,
        coupon_no INTEGER,
        system_type TEXT,
        total_odds REAL,
        matches_json TEXT,
        status TEXT DEFAULT 'PENDING',
        hit_count INTEGER DEFAULT 0,
        total_matches INTEGER DEFAULT 0,
        resolved_count INTEGER DEFAULT 0,
        won_odds REAL DEFAULT 0.0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")

    _ensure_column(c, "saved_coupons", "status", "TEXT DEFAULT 'PENDING'")
    _ensure_column(c, "saved_coupons", "hit_count", "INTEGER DEFAULT 0")
    _ensure_column(c, "saved_coupons", "total_matches", "INTEGER DEFAULT 0")
    _ensure_column(c, "saved_coupons", "resolved_count", "INTEGER DEFAULT 0")
    _ensure_column(c, "saved_coupons", "won_odds", "REAL DEFAULT 0.0")
    _ensure_column(c, "saved_coupons", "updated_at", "TIMESTAMP")

    # Akıllı Global Öğrenme Tabloları (Binlerce Biten Maçtan Lig & Takım Karakteristiği Öğrenme)
    c.execute("""CREATE TABLE IF NOT EXISTS processed_learning_matches (
        match_uid TEXT PRIMARY KEY,
        match_date TEXT,
        league TEXT,
        home TEXT,
        away TEXT,
        ft_score TEXT,
        ht_score TEXT,
        ingested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS learned_league_profiles (
        league_key TEXT PRIMARY KEY,
        league_name TEXT,
        matches_learned INTEGER DEFAULT 0,
        total_goals INTEGER DEFAULT 0,
        home_wins INTEGER DEFAULT 0,
        draws INTEGER DEFAULT 0,
        away_wins INTEGER DEFAULT 0,
        over25_count INTEGER DEFAULT 0,
        under35_count INTEGER DEFAULT 0,
        btts_count INTEGER DEFAULT 0,
        ht_goal_count INTEGER DEFAULT 0,
        avg_goals REAL DEFAULT 2.5,
        over25_rate REAL DEFAULT 50.0,
        under35_rate REAL DEFAULT 70.0,
        btts_rate REAL DEFAULT 50.0,
        draw_rate REAL DEFAULT 25.0,
        ht_goal_rate REAL DEFAULT 68.0,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS learned_team_profiles (
        team_key TEXT PRIMARY KEY,
        team_name TEXT,
        matches_learned INTEGER DEFAULT 0,
        wins INTEGER DEFAULT 0,
        draws INTEGER DEFAULT 0,
        losses INTEGER DEFAULT 0,
        goals_for INTEGER DEFAULT 0,
        goals_against INTEGER DEFAULT 0,
        over25_count INTEGER DEFAULT 0,
        btts_count INTEGER DEFAULT 0,
        clean_sheets INTEGER DEFAULT 0,
        failed_to_score INTEGER DEFAULT 0,
        avg_gf REAL DEFAULT 1.3,
        avg_ga REAL DEFAULT 1.2,
        home_matches INTEGER DEFAULT 0,
        away_matches INTEGER DEFAULT 0,
        home_gf INTEGER DEFAULT 0,
        home_ga INTEGER DEFAULT 0,
        away_gf INTEGER DEFAULT 0,
        away_ga INTEGER DEFAULT 0,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")
    _ensure_column(c, "learned_team_profiles", "home_matches", "INTEGER DEFAULT 0")
    _ensure_column(c, "learned_team_profiles", "away_matches", "INTEGER DEFAULT 0")
    _ensure_column(c, "learned_team_profiles", "home_gf", "INTEGER DEFAULT 0")
    _ensure_column(c, "learned_team_profiles", "home_ga", "INTEGER DEFAULT 0")
    _ensure_column(c, "learned_team_profiles", "away_gf", "INTEGER DEFAULT 0")
    _ensure_column(c, "learned_team_profiles", "away_ga", "INTEGER DEFAULT 0")

    # Öz-Kalibrasyonlu Simülasyon Doğrulama Tabloları
    c.execute("""CREATE TABLE IF NOT EXISTS simulation_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        match_key TEXT UNIQUE,
        brid TEXT,
        home_team TEXT,
        away_team TEXT,
        league TEXT,
        match_date TEXT,
        sim_home_xg REAL,
        sim_away_xg REAL,
        featured_score TEXT,
        top_5_scores_json TEXT,
        mc_home_pct REAL,
        mc_draw_pct REAL,
        mc_away_pct REAL,
        mc_over25_pct REAL,
        mc_under35_pct REAL,
        mc_btts_pct REAL,
        sim_verdict TEXT,
        predicted_side TEXT,
        status TEXT DEFAULT 'PENDING',
        actual_score TEXT,
        actual_ht_score TEXT,
        side_correct INTEGER DEFAULT 0,
        verdict_won INTEGER DEFAULT 0,
        score_in_top5 INTEGER DEFAULT 0,
        exact_score_hit INTEGER DEFAULT 0,
        xg_mae REAL,
        calibration_note TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        verified_at TIMESTAMP
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS sim_calibration (
        scope_key TEXT PRIMARY KEY,
        home_xg_bias REAL DEFAULT 0.0,
        away_xg_bias REAL DEFAULT 0.0,
        ovr_sensitivity REAL DEFAULT 0.048,
        fan_weight REAL DEFAULT 0.011,
        chem_weight REAL DEFAULT 0.012,
        draw_boost REAL DEFAULT 0.0,
        verified_count INTEGER DEFAULT 0,
        side_hits INTEGER DEFAULT 0,
        verdict_hits INTEGER DEFAULT 0,
        top5_hits INTEGER DEFAULT 0,
        exact_hits INTEGER DEFAULT 0,
        sum_xg_mae REAL DEFAULT 0.0,
        side_accuracy_pct REAL DEFAULT 0.0,
        verdict_accuracy_pct REAL DEFAULT 0.0,
        top5_hit_pct REAL DEFAULT 0.0,
        exact_hit_pct REAL DEFAULT 0.0,
        avg_xg_mae REAL DEFAULT 0.0,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")

    c.execute("""INSERT OR IGNORE INTO sim_calibration (scope_key) VALUES ('GLOBAL')""")
    # Güvenli xG kalibrasyon tavan sınırı (±0.20) — aşırı deplasman/ev baskılamasını önler
    c.execute("""UPDATE sim_calibration
        SET home_xg_bias = CASE WHEN home_xg_bias > 0.20 THEN 0.20 WHEN home_xg_bias < -0.20 THEN -0.20 ELSE home_xg_bias END,
            away_xg_bias = CASE WHEN away_xg_bias > 0.20 THEN 0.20 WHEN away_xg_bias < -0.20 THEN -0.20 ELSE away_xg_bias END""")

    # Kapanış Oranı (CLV) & Canlı Oran Düşüşü (Smart Money) Takip Tablosu
    c.execute("""CREATE TABLE IF NOT EXISTS odds_snapshots (
        match_code TEXT PRIMARY KEY,
        brid TEXT,
        home_team TEXT,
        away_team TEXT,
        league TEXT,
        match_date TEXT,
        open_o1 REAL,
        open_ox REAL,
        open_o2 REAL,
        open_o25 REAL,
        open_u25 REAL,
        open_kg REAL,
        last_o1 REAL,
        last_ox REAL,
        last_o2 REAL,
        last_o25 REAL,
        last_u25 REAL,
        last_kg REAL,
        first_seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        last_seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")
    try:
        c.execute("ALTER TABLE predictions ADD COLUMN clv_pct REAL")
    except Exception:
        pass

    # Tüm Canlı Bülten Simülasyon & Tahmin Doğrulama Sütunları (500-1000+ Maç/Gün Otonom Öğrenme)
    sim_extra_cols = [
        ("source_type", "TEXT DEFAULT 'MANUAL'"),
        ("is_elite", "INTEGER DEFAULT 0"),
        ("analysis_pred", "TEXT"),
        ("analysis_odds", "REAL"),
        ("analysis_won", "INTEGER DEFAULT 0"),
        ("mc_over15_pct", "REAL"),
        ("mc_ht05_pct", "REAL"),
        ("ou25_correct", "INTEGER DEFAULT 0"),
        ("btts_correct", "INTEGER DEFAULT 0"),
        ("ht_correct", "INTEGER"),
        ("brier_score", "REAL"),
        ("mc_xx_pct", "REAL DEFAULT 0.0"),
        ("mc_1x_pct", "REAL DEFAULT 0.0"),
        ("mc_2x_pct", "REAL DEFAULT 0.0"),
        ("draw_radar_tier", "TEXT DEFAULT ''"),
        ("draw_radar_market", "TEXT DEFAULT ''"),
    ]
    for col_nm, col_def in sim_extra_cols:
        try:
            c.execute(f"ALTER TABLE simulation_logs ADD COLUMN {col_nm} {col_def}")
        except Exception:
            pass
    try:
        c.execute("CREATE INDEX IF NOT EXISTS idx_sim_logs_status_date ON simulation_logs(status, match_date)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_sim_logs_brid ON simulation_logs(brid)")
    except Exception:
        pass

    # v17.0 Quant-Lab: Constantinou & Fenton (2013) Ev/Deplasman Pi-Rating Tablosu & RPS/Sıcaklık Kalibrasyonu
    c.execute("""CREATE TABLE IF NOT EXISTS team_pi_ratings (
        team_key TEXT PRIMARY KEY,
        team_name TEXT,
        r_home REAL DEFAULT 0.0,
        r_away REAL DEFAULT 0.0,
        matches_played INTEGER DEFAULT 0,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")

    # v19.0 / v20.0: Zaman-Bozunumlu Rakip-Düzeltmeli Dinamik Attack/Defense State-Space + Glicko-2 Elo + Yorgunluk
    c.execute("""CREATE TABLE IF NOT EXISTS team_strength_models (
        team_key TEXT PRIMARY KEY,
        team_name TEXT,
        category TEXT DEFAULT 'SENIOR_MEN',
        region TEXT DEFAULT 'eu',
        att_overall REAL DEFAULT 0.0,
        def_overall REAL DEFAULT 0.0,
        att_home REAL DEFAULT 0.0,
        def_home REAL DEFAULT 0.0,
        att_away REAL DEFAULT 0.0,
        def_away REAL DEFAULT 0.0,
        uncertainty REAL DEFAULT 0.45,
        form_ema5 REAL DEFAULT 0.0,
        form_ema20 REAL DEFAULT 0.0,
        momentum REAL DEFAULT 0.0,
        eff_matches REAL DEFAULT 0.0,
        last_match_date TEXT,
        elo_rating REAL DEFAULT 1500.0,
        elo_rd REAL DEFAULT 180.0,
        recent_dates_json TEXT DEFAULT '[]',
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")
    for col_nm, col_def in (
        ("elo_rating", "REAL DEFAULT 1500.0"),
        ("elo_rd", "REAL DEFAULT 180.0"),
        ("recent_dates_json", "TEXT DEFAULT '[]'"),
    ):
        _ensure_column(c, "team_strength_models", col_nm, col_def)

    # v20.0 Pure-NumPy ML Modelleri (GBDT + RPS-Softmax Stacker + İkili Pazar Uzmanları)
    c.execute("""CREATE TABLE IF NOT EXISTS ml_models (
        model_key TEXT PRIMARY KEY,
        version TEXT,
        payload_json TEXT,
        metrics_json TEXT,
        train_samples INTEGER DEFAULT 0,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")

    # v21.0 2+ Yıllık Ampirik Oran-Sonuç Tuzak & Değer Tablosu (Global 30K+ ve Canlı Nesine Oranları)
    c.execute("""CREATE TABLE IF NOT EXISTS odds_band_stats (
        source_book TEXT NOT NULL,
        market_side TEXT NOT NULL,
        band_key TEXT NOT NULL,
        band_lo REAL DEFAULT 1.0,
        band_hi REAL DEFAULT 99.0,
        sample_size INTEGER DEFAULT 0,
        hit_count INTEGER DEFAULT 0,
        hit_rate REAL DEFAULT 0.0,
        draw_rate REAL DEFAULT 0.0,
        opp_rate REAL DEFAULT 0.0,
        dc_rate REAL DEFAULT 0.0,
        over25_rate REAL DEFAULT 0.0,
        btts_rate REAL DEFAULT 0.0,
        comeback_rate REAL DEFAULT 0.0,
        avg_odd REAL DEFAULT 0.0,
        flat_roi_pct REAL DEFAULT 0.0,
        trap_score REAL DEFAULT 0.0,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (source_book, market_side, band_key)
    )""")

    # v21.0 43K+ Maçlık İY/MS (HT/FT: 1/1, X/1, 2/1, 1/X, X/X, 2/X, 1/2, X/2, 2/2) Örüntü Tablosu
    c.execute("""CREATE TABLE IF NOT EXISTS htft_pattern_stats (
        profile_key TEXT NOT NULL,
        league_key TEXT NOT NULL DEFAULT 'GLOBAL',
        htft_code TEXT NOT NULL,
        sample_size INTEGER DEFAULT 0,
        hit_count INTEGER DEFAULT 0,
        hit_rate REAL DEFAULT 0.0,
        fair_odd REAL DEFAULT 10.0,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (profile_key, league_key, htft_code)
    )""")

    # v21.0 Lig Bazlı Zengin İstatistik Profili (Şut, İsabetli Şut, Korner, Sarı/Kırmızı Kart, Faul, 1Y/2Y Gol, İlk Gol/Ofsayt/Kart)
    c.execute("""CREATE TABLE IF NOT EXISTS league_rich_stats (
        league_key TEXT PRIMARY KEY,
        league_name TEXT,
        sample_size INTEGER DEFAULT 0,
        avg_shots REAL DEFAULT 25.0,
        avg_sot REAL DEFAULT 8.8,
        avg_corners REAL DEFAULT 9.6,
        avg_yellows REAL DEFAULT 4.1,
        avg_reds REAL DEFAULT 0.18,
        avg_fouls REAL DEFAULT 23.8,
        avg_ht_goals REAL DEFAULT 1.22,
        avg_sh_goals REAL DEFAULT 1.52,
        sh_gt_ht_pct REAL DEFAULT 44.3,
        comeback_pct REAL DEFAULT 5.1,
        first_goal_fav_pct REAL DEFAULT 61.5,
        first_goal_wins_pct REAL DEFAULT 71.6,
        first_card_away_pct REAL DEFAULT 52.9,
        first_offside_away_pct REAL DEFAULT 55.3,
        avg_offsides REAL DEFAULT 2.95,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")

    # v21.0 Sistem Meta & 2 Yıllık Arşiv Sayaçları
    c.execute("""CREATE TABLE IF NOT EXISTS system_meta (
        meta_key TEXT PRIMARY KEY,
        meta_value TEXT,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")

    # v22.0 Kapalı-Devre Hata Hafızası (Lig xG sapması, Lig-Pazar blokları, Takım-Taraf tekrarlayan hata kilidi)
    c.execute("""CREATE TABLE IF NOT EXISTS error_memory_stats (
        scope_type TEXT NOT NULL,
        scope_key TEXT NOT NULL,
        sample_size INTEGER DEFAULT 0,
        hits INTEGER DEFAULT 0,
        hit_rate REAL DEFAULT 50.0,
        expected_rate REAL DEFAULT 50.0,
        calibration_gap REAL DEFAULT 0.0,
        xg_err_h REAL DEFAULT 0.0,
        xg_err_a REAL DEFAULT 0.0,
        penalty_score REAL DEFAULT 0.0,
        is_blocked INTEGER DEFAULT 0,
        note TEXT,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (scope_type, scope_key)
    )""")

    # v22.0 Hakem Sertlik & Gol Profili
    c.execute("""CREATE TABLE IF NOT EXISTS referee_profiles (
        ref_key TEXT PRIMARY KEY,
        ref_name TEXT,
        matches INTEGER DEFAULT 0,
        avg_yellows REAL DEFAULT 4.1,
        avg_reds REAL DEFAULT 0.18,
        avg_penalties REAL DEFAULT 0.24,
        avg_goals REAL DEFAULT 2.55,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")
    _ensure_column(c, "referee_profiles", "avg_penalties", "REAL DEFAULT 0.24")

    # v33.0 10 Yıllık Derin Takım & Lig DNA Arşivi (2016-2026, 118.969 Gerçek Maç)
    c.execute("""CREATE TABLE IF NOT EXISTS team_10yr_dna (
        team_key TEXT PRIMARY KEY,
        team_name TEXT,
        matches INTEGER DEFAULT 0,
        home_matches INTEGER DEFAULT 0,
        away_matches INTEGER DEFAULT 0,
        home_gf_avg REAL DEFAULT 1.40,
        home_ga_avg REAL DEFAULT 1.10,
        away_gf_avg REAL DEFAULT 1.10,
        away_ga_avg REAL DEFAULT 1.40,
        home_ppg REAL DEFAULT 1.55,
        away_ppg REAL DEFAULT 1.15,
        home_fortress_idx REAL DEFAULT 0.40,
        sot_conv_rate REAL DEFAULT 0.30,
        shots_pg REAL DEFAULT 12.0,
        sot_pg REAL DEFAULT 4.2,
        corners_pg REAL DEFAULT 5.0,
        yellows_pg REAL DEFAULT 2.0,
        reds_pg REAL DEFAULT 0.09,
        draw_rate REAL DEFAULT 26.0,
        over25_rate REAL DEFAULT 50.0,
        btts_rate REAL DEFAULT 50.0,
        ht_lead_hold_rate REAL DEFAULT 78.0,
        comeback_rate REAL DEFAULT 14.0,
        latest_elo REAL DEFAULT 1500.0,
        latest_form5 REAL DEFAULT 7.0,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")
    # v34.0 Zaman-Bozunumlu + Bayesian Shrinkage Sentetik xG, Bitiricilik Regresyonu & Takım Özel İY Payı
    for col_nm, col_def in (
        ("td_home_att", "REAL DEFAULT 1.0"),
        ("td_home_def", "REAL DEFAULT 1.0"),
        ("td_away_att", "REAL DEFAULT 1.0"),
        ("td_away_def", "REAL DEFAULT 1.0"),
        ("syn_home_xg", "REAL DEFAULT 1.38"),
        ("syn_away_xg", "REAL DEFAULT 1.12"),
        ("team_ht_share", "REAL DEFAULT 0.438"),
        ("home_xg_overperf", "REAL DEFAULT 0.0"),
        ("away_xg_overperf", "REAL DEFAULT 0.0"),
        ("weighted_matches", "REAL DEFAULT 0.0"),
    ):
        _ensure_column(c, "team_10yr_dna", col_nm, col_def)

    c.execute("""CREATE TABLE IF NOT EXISTS league_10yr_profile (
        div_key TEXT PRIMARY KEY,
        matches INTEGER DEFAULT 0,
        avg_goals REAL DEFAULT 2.60,
        home_win_rate REAL DEFAULT 44.5,
        draw_rate REAL DEFAULT 26.0,
        away_win_rate REAL DEFAULT 29.5,
        over25_rate REAL DEFAULT 50.0,
        btts_rate REAL DEFAULT 50.0,
        avg_yellows REAL DEFAULT 4.1,
        avg_reds REAL DEFAULT 0.18,
        avg_fouls REAL DEFAULT 23.0,
        avg_corners REAL DEFAULT 9.8,
        avg_sot REAL DEFAULT 8.4,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")
    # v34.0 Lig-Bazlı MLE Dixon-Coles rho, Optimal Time-Decay xi & Kırmızı-Kart Düzeltmeli Sentetik xG Katsayıları
    for col_nm, col_def in (
        ("mle_rho", "REAL DEFAULT -0.11"),
        ("optimal_xi", "REAL DEFAULT 0.0045"),
        ("xg_w_sot", "REAL DEFAULT 0.30"),
        ("xg_w_soff", "REAL DEFAULT 0.04"),
        ("xg_w_cor", "REAL DEFAULT 0.025"),
        ("avg_ht_share", "REAL DEFAULT 0.438"),
    ):
        _ensure_column(c, "league_10yr_profile", col_nm, col_def)

    # v35.0 Derin Takım Dakika/Sertlik/Taktik/Fizik DNA'sı (Sportradar 6-Blok Gol & Kart Isısı + Özgün Son-10 Ev/Dep)
    c.execute("""CREATE TABLE IF NOT EXISTS team_deep_dna (
        team_key TEXT PRIMARY KEY,
        team_name TEXT,
        sr_uid INTEGER DEFAULT 0,
        goals_scored_min_json TEXT DEFAULT '[0,0,0,0,0,0]',
        goals_conceded_min_json TEXT DEFAULT '[0,0,0,0,0,0]',
        cards_heat_min_json TEXT DEFAULT '[0,0,0,0,0,0]',
        timeline_matches INTEGER DEFAULT 0,
        last10_all_gf REAL DEFAULT 0.0,
        last10_all_ga REAL DEFAULT 0.0,
        last10_all_ppg REAL DEFAULT 0.0,
        last10_home_gf REAL DEFAULT 0.0,
        last10_home_ga REAL DEFAULT 0.0,
        last10_home_ppg REAL DEFAULT 0.0,
        last10_home_n INTEGER DEFAULT 0,
        last10_away_gf REAL DEFAULT 0.0,
        last10_away_ga REAL DEFAULT 0.0,
        last10_away_ppg REAL DEFAULT 0.0,
        last10_away_n INTEGER DEFAULT 0,
        shots_on_goal_pg REAL DEFAULT 0.0,
        shots_off_goal_pg REAL DEFAULT 0.0,
        shots_blocked_pg REAL DEFAULT 0.0,
        woodwork_pg REAL DEFAULT 0.0,
        possession_pct REAL DEFAULT 50.0,
        corners_pg REAL DEFAULT 0.0,
        freekicks_pg REAL DEFAULT 0.0,
        yellows_pg REAL DEFAULT 0.0,
        reds_pg REAL DEFAULT 0.0,
        clean_sheet_pct REAL DEFAULT 0.0,
        failed_to_score_pct REAL DEFAULT 0.0,
        pen_scored INTEGER DEFAULT 0,
        pen_missed INTEGER DEFAULT 0,
        min_per_goal_scored REAL DEFAULT 0.0,
        min_per_goal_conceded REAL DEFAULT 0.0,
        first_goal_rate REAL DEFAULT 50.0,
        last_goal_76_90_rate REAL DEFAULT 22.0,
        comeback_rate REAL DEFAULT 14.0,
        spirit_index REAL DEFAULT 50.0,
        avg_height_cm REAL DEFAULT 181.0,
        avg_age REAL DEFAULT 25.5,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")

    # v35.0 Takım Bazlı Hava Durumu Performans Hafızası (CLEAR / CLOUDY / RAIN / FOG / STORM_SNOW)
    c.execute("""CREATE TABLE IF NOT EXISTS team_weather_perf (
        team_key TEXT NOT NULL,
        weather_cat TEXT NOT NULL,
        matches INTEGER DEFAULT 0,
        wins INTEGER DEFAULT 0,
        draws INTEGER DEFAULT 0,
        losses INTEGER DEFAULT 0,
        gf INTEGER DEFAULT 0,
        ga INTEGER DEFAULT 0,
        o25_cnt INTEGER DEFAULT 0,
        btts_cnt INTEGER DEFAULT 0,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (team_key, weather_cat)
    )""")

    # v35.0 Basketbol 7/24 Tahmin & Öğrenme Kayıtları (EuroLeague, NBA, BSL, EuroCup vb.)
    c.execute("""CREATE TABLE IF NOT EXISTS basketball_logs (
        match_key TEXT PRIMARY KEY,
        brid TEXT DEFAULT '',
        match_date TEXT DEFAULT '',
        league TEXT DEFAULT '',
        home_team TEXT DEFAULT '',
        away_team TEXT DEFAULT '',
        pick_market TEXT DEFAULT '',
        pick_odd REAL DEFAULT 0.0,
        p_true REAL DEFAULT 0.0,
        p_mkt REAL DEFAULT 0.0,
        proj_home REAL DEFAULT 0.0,
        proj_away REAL DEFAULT 0.0,
        status TEXT DEFAULT 'PENDING',
        actual_score TEXT DEFAULT '',
        won INTEGER,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        verified_at TIMESTAMP
    )""")
    _ensure_column(c, "simulation_logs", "timeline_mined", "INTEGER DEFAULT 0")
    _ensure_column(c, "simulation_logs", "weather_cat", "TEXT DEFAULT ''")
    # v37.0 Kapalı Öğrenme: F13 Veri Ağı katkısı, kaynakları ve doğrulama durumu
    _ensure_column(c, "simulation_logs", "f13_dlh", "REAL DEFAULT 0.0")
    _ensure_column(c, "simulation_logs", "f13_dla", "REAL DEFAULT 0.0")
    _ensure_column(c, "simulation_logs", "f13_note", "TEXT DEFAULT ''")
    _ensure_column(c, "simulation_logs", "f13_source_keys", "TEXT DEFAULT ''")
    _ensure_column(c, "simulation_logs", "f13_signal_tags", "TEXT DEFAULT ''")
    _ensure_column(c, "simulation_logs", "f13_evaluated", "INTEGER DEFAULT 0")

    # v36.0 8-Kanal Otonom Futbol & Basketbol Veri Madenciliği ve Bilgi Ağı (FTS5 Destekli)
    c.execute("""CREATE TABLE IF NOT EXISTS mined_knowledge_corpus (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        content_hash TEXT UNIQUE NOT NULL,
        sport TEXT DEFAULT 'FOOTBALL',
        channel TEXT DEFAULT 'GOOGLE_WEB',
        source_key TEXT DEFAULT '',
        source_name TEXT DEFAULT '',
        lang TEXT DEFAULT 'tr',
        title TEXT DEFAULT '',
        summary TEXT DEFAULT '',
        body_excerpt TEXT DEFAULT '',
        url TEXT DEFAULT '',
        published_at TEXT DEFAULT '',
        signal_type TEXT DEFAULT 'GENERAL_INTEL',
        sentiment REAL DEFAULT 0.0,
        quality_score REAL DEFAULT 50.0,
        entities_json TEXT DEFAULT '[]',
        tactical_tags_json TEXT DEFAULT '[]',
        extracted_market TEXT DEFAULT '',
        mined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_mkc_sport_ch ON mined_knowledge_corpus(sport, channel)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_mkc_sig ON mined_knowledge_corpus(signal_type, quality_score)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_mkc_mined_at ON mined_knowledge_corpus(mined_at)")

    c.execute("""CREATE TABLE IF NOT EXISTS mined_team_signals (
        team_key TEXT NOT NULL,
        sport TEXT NOT NULL DEFAULT 'FOOTBALL',
        team_name TEXT DEFAULT '',
        injury_att_score REAL DEFAULT 0.0,
        injury_def_score REAL DEFAULT 0.0,
        injury_gk_flag INTEGER DEFAULT 0,
        injury_return_score REAL DEFAULT 0.0,
        rotation_risk REAL DEFAULT 0.0,
        new_coach_flag INTEGER DEFAULT 0,
        crisis_score REAL DEFAULT 0.0,
        surge_score REAL DEFAULT 0.0,
        press_score REAL DEFAULT 0.0,
        low_block_score REAL DEFAULT 0.0,
        referee_heat REAL DEFAULT 0.0,
        mention_count_72h INTEGER DEFAULT 0,
        avg_sentiment REAL DEFAULT 0.0,
        top_pick_market TEXT DEFAULT '',
        top_pick_votes INTEGER DEFAULT 0,
        top_headline TEXT DEFAULT '',
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (team_key, sport)
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS miner_source_registry (
        source_key TEXT PRIMARY KEY,
        source_name TEXT DEFAULT '',
        channel TEXT DEFAULT 'GOOGLE_WEB',
        sport TEXT DEFAULT 'FOOTBALL',
        lang TEXT DEFAULT 'tr',
        url TEXT DEFAULT '',
        trust_weight REAL DEFAULT 1.0,
        total_mined INTEGER DEFAULT 0,
        high_signal_cnt INTEGER DEFAULT 0,
        last_status TEXT DEFAULT 'PENDING',
        last_items INTEGER DEFAULT 0,
        last_elapsed_ms INTEGER DEFAULT 0,
        last_error TEXT DEFAULT '',
        last_polled_at TEXT DEFAULT ''
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS miner_custom_queries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        query_text TEXT UNIQUE NOT NULL,
        sport TEXT DEFAULT 'BOTH',
        is_active INTEGER DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS miner_signal_calibration (
        signal_key TEXT PRIMARY KEY,
        sample_n INTEGER DEFAULT 0,
        helped_n INTEGER DEFAULT 0,
        hurt_n INTEGER DEFAULT 0,
        avg_delta REAL DEFAULT 0.0,
        learned_mult REAL DEFAULT 1.0,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")

    # v38.0 Otonom Maç İzleme Raporları (Dakika-Dakika Futbol & Çeyrek Basketbol) + Takım Kırılma DNA'sı
    c.execute("""CREATE TABLE IF NOT EXISTS match_watch_reports (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        match_key TEXT UNIQUE NOT NULL,
        sport TEXT NOT NULL DEFAULT 'FOOTBALL',
        brid TEXT DEFAULT '',
        match_date TEXT DEFAULT '',
        league TEXT DEFAULT '',
        home_team TEXT DEFAULT '',
        away_team TEXT DEFAULT '',
        ht_score TEXT DEFAULT '',
        ft_score TEXT DEFAULT '',
        quarters_json TEXT DEFAULT '',
        flow_type TEXT DEFAULT 'STANDARD',
        turning_points_json TEXT DEFAULT '[]',
        key_factors_json TEXT DEFAULT '{}',
        report_text TEXT DEFAULT '',
        events_count INTEGER DEFAULT 0,
        watched_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_mwr_sport_date ON match_watch_reports(sport, match_date)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_mwr_flow ON match_watch_reports(flow_type)")

    c.execute("""CREATE TABLE IF NOT EXISTS team_gameflow_dna (
        team_key TEXT NOT NULL,
        sport TEXT NOT NULL DEFAULT 'FOOTBALL',
        team_name TEXT DEFAULT '',
        matches_n INTEGER DEFAULT 0,
        ht_led_n INTEGER DEFAULT 0,
        ht_led_won INTEGER DEFAULT 0,
        ht_led_drew INTEGER DEFAULT 0,
        ht_led_lost INTEGER DEFAULT 0,
        ht_trailed_n INTEGER DEFAULT 0,
        ht_trailed_drew INTEGER DEFAULT 0,
        ht_trailed_won INTEGER DEFAULT 0,
        ht_draw_n INTEGER DEFAULT 0,
        ht_draw_stayed_draw INTEGER DEFAULT 0,
        lead_blown_pct REAL DEFAULT 24.8,
        comeback_pct REAL DEFAULT 24.8,
        draw_lock_pct REAL DEFAULT 35.7,
        late_goals_for INTEGER DEFAULT 0,
        late_goals_against INTEGER DEFAULT 0,
        red_cards_for INTEGER DEFAULT 0,
        red_cards_against INTEGER DEFAULT 0,
        var_events INTEGER DEFAULT 0,
        gk_saves_avg REAL DEFAULT 0.0,
        sot_pressure_2h REAL DEFAULT 0.0,
        q34_diff_avg REAL DEFAULT 0.0,
        watched_events_n INTEGER DEFAULT 0,
        profile_tag TEXT DEFAULT '',
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (team_key, sport)
    )""")

    # v39.0 6+ Gol (5.5 Üst) Tarihsel Lig & Son-10 Takım Gol DNA Tabloları
    c.execute("""CREATE TABLE IF NOT EXISTS goals6plus_league_dna (
        league_key TEXT PRIMARY KEY,
        league_name TEXT DEFAULT '',
        matches_n INTEGER DEFAULT 0,
        avg_goals REAL DEFAULT 2.70,
        p4_pct REAL DEFAULT 34.0,
        p5_pct REAL DEFAULT 18.5,
        p6_pct REAL DEFAULT 9.0,
        p6_shrunk_pct REAL DEFAULT 9.0,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS goals6plus_team_dna (
        team_key TEXT PRIMARY KEY,
        team_name TEXT DEFAULT '',
        matches_n INTEGER DEFAULT 0,
        avg_tot_all REAL DEFAULT 2.70,
        avg_gf_all REAL DEFAULT 1.35,
        avg_ga_all REAL DEFAULT 1.35,
        p4_all_pct REAL DEFAULT 34.0,
        p5_all_pct REAL DEFAULT 18.5,
        p6_all_pct REAL DEFAULT 9.0,
        l10_n INTEGER DEFAULT 0,
        l10_avg_tot REAL DEFAULT 2.70,
        l10_avg_gf REAL DEFAULT 1.35,
        l10_avg_ga REAL DEFAULT 1.35,
        l10_p4_pct REAL DEFAULT 34.0,
        l10_p5_pct REAL DEFAULT 18.5,
        l10_p6_pct REAL DEFAULT 9.0,
        l10_home_avg_tot REAL DEFAULT 2.70,
        l10_away_avg_tot REAL DEFAULT 2.70,
        p6_shrunk_pct REAL DEFAULT 9.0,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_g6_lg_p6 ON goals6plus_league_dna(p6_shrunk_pct DESC)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_g6_tm_l10 ON goals6plus_team_dna(l10_avg_tot DESC, l10_p6_pct DESC)")
    _ensure_column(c, "mined_team_signals", "top_source_keys", "TEXT DEFAULT ''")
    _ensure_column(c, "miner_source_registry", "eval_count", "INTEGER DEFAULT 0")
    _ensure_column(c, "miner_source_registry", "eval_hits", "INTEGER DEFAULT 0")
    _ensure_column(c, "miner_source_registry", "eval_brier_delta", "REAL DEFAULT 0.0")
    _ensure_column(c, "miner_source_registry", "base_trust_weight", "REAL DEFAULT 1.0")
    try:
        c.execute("UPDATE miner_source_registry SET base_trust_weight = trust_weight WHERE COALESCE(eval_count, 0) = 0 AND trust_weight IS NOT NULL")
    except Exception:
        pass

    try:
        c.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS mined_knowledge_fts USING fts5(
            corpus_id UNINDEXED, title, summary, body_excerpt, tags, entities
        )""")
    except Exception:
        pass

    # v23.0 Simülasyon Maç Sonu Otopsi Kaydı ve Tekrarlayan Hata Örüntüleri
    c.execute("""CREATE TABLE IF NOT EXISTS sim_autopsy_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sim_log_id INTEGER UNIQUE,
        match_date TEXT,
        league TEXT,
        home_team TEXT,
        away_team TEXT,
        sim_verdict TEXT,
        analysis_pred TEXT,
        featured_score TEXT,
        actual_score TEXT,
        sim_home_xg REAL,
        sim_away_xg REAL,
        actual_hg INTEGER,
        actual_ag INTEGER,
        error_type TEXT,
        severity TEXT,
        root_cause TEXT,
        corrective_action TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")
    _ensure_column(c, "sim_autopsy_log", "f13_verdict", "TEXT DEFAULT ''")
    c.execute("""CREATE TABLE IF NOT EXISTS sim_error_patterns (
        pattern_key TEXT PRIMARY KEY,
        error_type TEXT,
        sample_size INTEGER DEFAULT 0,
        miss_count INTEGER DEFAULT 0,
        avg_xg_err_h REAL DEFAULT 0.0,
        avg_xg_err_a REAL DEFAULT 0.0,
        weight_penalty REAL DEFAULT 0.0,
        is_active INTEGER DEFAULT 1,
        note TEXT,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")

    # v26.0 Telegram Swarm-Intel İstihbarat Ağı Tabloları
    c.execute("""CREATE TABLE IF NOT EXISTS tg_sources (
        username TEXT PRIMARY KEY,
        title TEXT DEFAULT '',
        discovery_query TEXT DEFAULT '',
        tier TEXT DEFAULT 'PROBATION',
        status TEXT DEFAULT 'ACTIVE',
        subscribers INTEGER DEFAULT 0,
        total_messages INTEGER DEFAULT 0,
        total_picks INTEGER DEFAULT 0,
        verified_picks INTEGER DEFAULT 0,
        wins INTEGER DEFAULT 0,
        losses INTEGER DEFAULT 0,
        hit_rate_pct REAL DEFAULT 0.0,
        flat_roi_pct REAL DEFAULT 0.0,
        avg_odds REAL DEFAULT 0.0,
        clv_avg_pct REAL DEFAULT 0.0,
        news_signals_count INTEGER DEFAULT 0,
        surprise_hits INTEGER DEFAULT 0,
        deleted_picks_count INTEGER DEFAULT 0,
        edited_after_kickoff_count INTEGER DEFAULT 0,
        dishonesty_rate REAL DEFAULT 0.0,
        league_specialties_json TEXT DEFAULT '{}',
        last_post_at TEXT DEFAULT '',
        last_polled_at TEXT DEFAULT '',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS tg_messages_raw (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL,
        msg_id INTEGER NOT NULL,
        posted_at TEXT DEFAULT '',
        text_hash TEXT DEFAULT '',
        text_snippet TEXT DEFAULT '',
        is_edited INTEGER DEFAULT 0,
        is_deleted INTEGER DEFAULT 0,
        first_seen_at TEXT DEFAULT CURRENT_TIMESTAMP,
        last_seen_at TEXT DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(username, msg_id)
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS tg_signals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL,
        msg_id INTEGER NOT NULL,
        brid TEXT DEFAULT '',
        match_key TEXT DEFAULT '',
        match_date TEXT DEFAULT '',
        league TEXT DEFAULT '',
        home_team TEXT DEFAULT '',
        away_team TEXT DEFAULT '',
        signal_type TEXT DEFAULT 'PICK',
        market TEXT DEFAULT '',
        raw_odd REAL DEFAULT 0.0,
        nesine_odd_at_post REAL DEFAULT 0.0,
        closing_odd REAL DEFAULT 0.0,
        clv_pct REAL DEFAULT 0.0,
        snippet TEXT DEFAULT '',
        is_prematch_locked INTEGER DEFAULT 1,
        status TEXT DEFAULT 'PENDING',
        actual_score TEXT DEFAULT '',
        ht_score TEXT DEFAULT '',
        beat_simulation INTEGER DEFAULT 0,
        posted_at TEXT DEFAULT '',
        verified_at TEXT DEFAULT '',
        UNIQUE(username, msg_id, match_key, market)
    )""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_tg_signals_brid ON tg_signals(brid)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_tg_signals_status ON tg_signals(status)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_tg_signals_match_date ON tg_signals(match_date)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_tg_messages_user ON tg_messages_raw(username, msg_id)")

    # v29.0 Son 3 Yıl (19.724 Maç) Beraberlik & İY/MS (MS X, X/X, 1/X, 2/X) Kıyas Tablosu
    c.execute("""CREATE TABLE IF NOT EXISTS draw_htft_benchmarks (
        scope_key TEXT PRIMARY KEY,
        category TEXT DEFAULT 'OVERALL',
        label TEXT DEFAULT '',
        sample_n INTEGER DEFAULT 0,
        draw_pct REAL DEFAULT 0.0,
        xx_pct REAL DEFAULT 0.0,
        hx1_pct REAL DEFAULT 0.0,
        ax2_pct REAL DEFAULT 0.0,
        avg_o1 REAL DEFAULT 0.0,
        avg_ox REAL DEFAULT 0.0,
        avg_o2 REAL DEFAULT 0.0,
        avg_u25 REAL DEFAULT 0.0,
        avg_o25 REAL DEFAULT 0.0,
        flat_roi_x REAL DEFAULT 0.0,
        sim_draw_pct REAL DEFAULT 0.0,
        sim_xx_pct REAL DEFAULT 0.0,
        sim_1x_pct REAL DEFAULT 0.0,
        sim_2x_pct REAL DEFAULT 0.0,
        note TEXT DEFAULT '',
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")

    # v27.0 Web, Spor Medyası, Köşe Yazarı, Forum & Resmi Editör İstihbaratı Tabloları
    c.execute("""CREATE TABLE IF NOT EXISTS web_intel_sources (
        source_key TEXT PRIMARY KEY,
        name TEXT DEFAULT '',
        category TEXT DEFAULT 'MEDIA_RSS',
        feed_url TEXT DEFAULT '',
        lang TEXT DEFAULT 'tr',
        status TEXT DEFAULT 'ACTIVE',
        total_items INTEGER DEFAULT 0,
        matched_signals INTEGER DEFAULT 0,
        verified_picks INTEGER DEFAULT 0,
        wins INTEGER DEFAULT 0,
        losses INTEGER DEFAULT 0,
        hit_rate_pct REAL DEFAULT 0.0,
        flat_roi_pct REAL DEFAULT 0.0,
        last_polled_at TEXT DEFAULT '',
        last_error TEXT DEFAULT '',
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS web_intel_signals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source_key TEXT NOT NULL,
        source_name TEXT DEFAULT '',
        source_category TEXT DEFAULT 'MEDIA_RSS',
        item_hash TEXT NOT NULL,
        brid TEXT DEFAULT '',
        match_key TEXT DEFAULT '',
        match_date TEXT DEFAULT '',
        league TEXT DEFAULT '',
        home_team TEXT DEFAULT '',
        away_team TEXT DEFAULT '',
        category TEXT DEFAULT 'NEWS',
        market TEXT DEFAULT '',
        nesine_odd_at_post REAL DEFAULT 0.0,
        title TEXT DEFAULT '',
        url TEXT DEFAULT '',
        snippet TEXT DEFAULT '',
        sentiment_score REAL DEFAULT 0.0,
        confidence_weight REAL DEFAULT 1.0,
        status TEXT DEFAULT 'PENDING',
        actual_score TEXT DEFAULT '',
        beat_simulation INTEGER DEFAULT 0,
        published_at TEXT DEFAULT '',
        verified_at TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(source_key, item_hash, match_key, category)
    )""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_web_signals_brid ON web_intel_signals(brid)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_web_signals_date ON web_intel_signals(match_date)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_web_signals_status ON web_intel_signals(status)")

    # v19.0 Lig-Bazlı MLE Dixon-Coles rho, Ev Avantajı, İY Gol Payı ve Overdispersion (Kappa)
    for col_nm, col_def in (
        ("dc_rho", "REAL DEFAULT -0.085"),
        ("home_adv", "REAL DEFAULT 0.24"),
        ("ht_goal_share", "REAL DEFAULT 0.435"),
        ("goal_dispersion", "REAL DEFAULT 16.0"),
    ):
        _ensure_column(c, "learned_league_profiles", col_nm, col_def)

    for col_nm, col_def in (
        ("rps_score", "REAL"),
        ("cond_win_scores_json", "TEXT DEFAULT ''"),
        ("tail_probs_json", "TEXT DEFAULT ''"),
        ("referee_penalty_rate", "REAL DEFAULT 0.0"),
        ("referee_card_median", "REAL DEFAULT 0.0"),
        ("ev_flag", "TEXT DEFAULT ''"),
        ("horizon_consensus", "TEXT DEFAULT ''"),
        ("confidence_band", "TEXT DEFAULT ''"),
        ("signal_tier", "TEXT DEFAULT ''"),
        ("signal_market", "TEXT DEFAULT ''"),
        ("signal_prob_pct", "REAL DEFAULT 0.0"),
        ("signal_reason", "TEXT DEFAULT ''"),
        ("knn_analog_json", "TEXT DEFAULT ''"),
        ("mcse_pct", "REAL DEFAULT 0.0"),
        ("tg_signal_count", "INTEGER DEFAULT 0"),
        ("tg_consensus_market", "TEXT DEFAULT ''"),
        ("tg_intel_flag", "TEXT DEFAULT ''"),
        ("tg_intel_json", "TEXT DEFAULT ''"),
        ("web_intel_count", "INTEGER DEFAULT 0"),
        ("web_intel_flag", "TEXT DEFAULT ''"),
        ("triple_confluence_tier", "TEXT DEFAULT ''"),
    ):
        _ensure_column(c, "simulation_logs", col_nm, col_def)
    _ensure_column(c, "sim_autopsy_log", "tg_intel_note", "TEXT DEFAULT ''")
    _ensure_column(c, "sim_autopsy_log", "web_intel_note", "TEXT DEFAULT ''")
    for col_nm, col_def in (
        ("ev_pct", "REAL DEFAULT 0.0"),
        ("ev_flag", "TEXT DEFAULT ''"),
        ("quarter_kelly_pct", "REAL DEFAULT 0.0"),
        ("horizon_consensus", "TEXT DEFAULT ''"),
        ("dual_trend_status", "TEXT DEFAULT ''"),
        ("is_prematch_locked", "INTEGER DEFAULT 0"),
        ("locked_at", "TEXT DEFAULT ''"),
    ):
        _ensure_column(c, "predictions", col_nm, col_def)
    _ensure_column(c, "saved_coupons", "shared_leg_risk_score", "REAL DEFAULT 0.0")
    _ensure_column(c, "referee_profiles", "avg_penalties", "REAL DEFAULT 0.24")
    for col_nm, col_def in (
        ("temperature", "REAL DEFAULT 1.0"),
        ("avg_rps", "REAL DEFAULT 0.0"),
        ("avg_brier", "REAL DEFAULT 0.0"),
        ("avg_logloss", "REAL DEFAULT 0.0"),
        ("avg_ece", "REAL DEFAULT 0.0"),
        ("calibration_curve_json", "TEXT"),
        ("dirichlet_params_json", "TEXT"),
        ("isotonic_knots_json", "TEXT"),
        ("market_cal_json", "TEXT"),
        ("meta_weights_json", "TEXT"),
    ):
        try:
            c.execute(f"ALTER TABLE sim_calibration ADD COLUMN {col_nm} {col_def}")
        except Exception:
            pass

    # Eğer eski COUNT(*) hatası nedeniyle KURAL-104'ün üzerine başka bir evrim kuralı yazıldıysa onu yeni ID'ye taşı ve KURAL-104'ü geri yükle
    c.execute("SELECT rule_name, category, description FROM system_rules WHERE rule_id='KURAL-104'")
    r104 = c.fetchone()
    if r104 and "Monte Carlo" not in (r104["rule_name"] or ""):
        c.execute("SELECT MAX(CAST(SUBSTR(rule_id, 7) AS INTEGER)) FROM system_rules")
        mx_id = (c.fetchone()[0] or 104) + 1
        c.execute("""INSERT OR IGNORE INTO system_rules
            (rule_id, rule_name, category, description, is_active, updated_at)
            VALUES (?, ?, ?, ?, 1, CURRENT_TIMESTAMP)""",
            (f"KURAL-{mx_id:02d}", r104["rule_name"], r104["category"], r104["description"]))
        c.execute("DELETE FROM system_rules WHERE rule_id='KURAL-104'")

    for rid, rn, cat, dsc in ALL_96_RULES:
        c.execute("""INSERT OR IGNORE INTO system_rules
            (rule_id, rule_name, category, description, is_active, updated_at)
            VALUES (?, ?, ?, ?, 1, CURRENT_TIMESTAMP)""", (rid, rn, cat, dsc))

    for tname, reason in DEFAULT_VETO_TEAMS:
        c.execute("""INSERT OR IGNORE INTO veto_teams (team_name, reason, is_active)
            VALUES (?, ?, 1)""", (tname, reason))

    # Seed historical matches if predictions table is empty
    c.execute("SELECT COUNT(*) FROM predictions")
    if c.fetchone()[0] == 0:
        for dt_str, mid, h, a, lg, pr, od, rid, rdesc, sc, st, rc in get_SEED_MATCHES():
            c.execute("""INSERT OR IGNORE INTO predictions
                (match_id, league, home_team, away_team, match_date, prediction, odds, rule_id, rule_desc, market_count, status, actual_score, failure_reason, resolved_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 95, ?, ?, ?, CURRENT_TIMESTAMP)""",
                (mid, lg, h, a, dt_str, pr, od, rid, rdesc, st, sc, rc))
            c.execute("""INSERT INTO autopsy_logs
                (pred_id, home, away, league, pred_type, actual_score, status, root_cause, lesson_learned)
                VALUES (last_insert_rowid(), ?, ?, ?, ?, ?, ?, ?, ?)""",
                (h, a, lg, pr, sc, st, rc, f"KURAL-{rid:02d}"))

    recalc_stats(conn)
    conn.commit()
    conn.close()


def recalc_stats(conn=None):
    close_after = False
    if conn is None:
        conn = sqlite3.connect(DB_PATH, timeout=30)
        conn.row_factory = sqlite3.Row
        close_after = True
    c = conn.cursor()
    c.execute("""SELECT
        COUNT(*),
        SUM(CASE WHEN status='WON' THEN 1 ELSE 0 END),
        SUM(CASE WHEN status='LOST' THEN 1 ELSE 0 END)
        FROM predictions WHERE status IN ('WON', 'LOST')""")
    row = c.fetchone()
    tot = row[0] or 0
    w = row[1] or 0
    l = row[2] or 0
    sr = round((w / tot * 100.0), 1) if tot > 0 else 0.0
    c.execute("""INSERT OR REPLACE INTO performance_stats
        (id, total_evaluated, wins, losses, success_rate, last_updated)
        VALUES (1, ?, ?, ?, ?, CURRENT_TIMESTAMP)""", (tot, w, l, sr))

    # Her kuralın gerçek tarihsel kazanma/kaybetme istatistiğini ve dinamik güven katsayısını hesapla
    c.execute("""SELECT rule_id,
        SUM(CASE WHEN status='WON' THEN 1 ELSE 0 END) as w_cnt,
        SUM(CASE WHEN status='LOST' THEN 1 ELSE 0 END) as l_cnt
        FROM predictions
        WHERE status IN ('WON', 'LOST') AND rule_id IS NOT NULL
        GROUP BY rule_id""")
    rule_perf = {}
    for r in c.fetchall():
        try:
            rnum = int(r[0])
            rule_perf[f"KURAL-{rnum:02d}"] = (int(r[1] or 0), int(r[2] or 0))
        except Exception:
            pass

    c.execute("SELECT rule_id, is_active FROM system_rules")
    all_r = c.fetchall()
    for r in all_r:
        rid_str = r[0]
        cur_active = int(r[1] or 0)
        rw, rl = rule_perf.get(rid_str, (0, 0))
        samp = rw + rl
        hr = round((rw / samp * 100.0), 1) if samp > 0 else 0.0
        cmod = 0
        new_active = cur_active
        if samp >= 4:
            if hr >= 84.0:
                cmod = 7
            elif hr >= 74.0:
                cmod = 4
            elif hr >= 62.0:
                cmod = 1
            elif hr <= 34.0 and samp >= 6:
                cmod = -10
                # Sürekli başarısız olan (>40 nolu) kuralları otonom olarak pasife çek (temel filtreler hariç)
                try:
                    rnum_int = int(str(rid_str).split("-")[1])
                except Exception:
                    rnum_int = 0
                if 40 < rnum_int <= 96 and cur_active == 1:
                    new_active = 0
            elif hr <= 45.0:
                cmod = -6
        c.execute("""UPDATE system_rules
            SET wins=?, losses=?, sample_size=?, hit_rate=?, confidence_mod=?, is_active=?
            WHERE rule_id=?""", (rw, rl, samp, hr, cmod, new_active, rid_str))

    c.execute("SELECT COUNT(*) FROM system_rules WHERE is_active=1")
    rcount = c.fetchone()[0] or 104
    c.execute("""INSERT OR REPLACE INTO evolution_parameters
        (id, total_lessons, last_evolution)
        VALUES (1, ?, CURRENT_TIMESTAMP)""", (rcount,))
    if close_after:
        conn.commit()
        conn.close()


def _is_cloud_sync_path(path_str: str) -> bool:
    p_low = str(path_str or "").replace("\\", "/").lower()
    return any(tok in p_low for tok in ("google_drive", "google drive", "googledrive", "onedrive", "dropbox", "icloud"))


def _local_backup_db_path() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.join(USER_HOME, ".nesine_pro_backup")
    return os.path.join(base, "NesineProQuant", "match_history_clean.db")


def ensure_db_integrity(db_path: str = None) -> bool:
    """
    Açılışta SQLite bütünlük denetimi (`PRAGMA quick_check`):
    - Google Drive / OneDrive eşitleme çatışması sonucu `database disk image is malformed`
      tespit edilirse bozuk dosyayı arşivleyip en güncel sağlam yedekten otomatik kurtarır.
    - Veritabanı sağlıklıysa Google Drive dışındaki yerel yedeği tazeler.
    """
    target = db_path or DB_PATH
    if not os.path.exists(target) or os.path.getsize(target) < 4096:
        return True
    is_ok = False
    try:
        conn = sqlite3.connect(target, timeout=20)
        if _is_cloud_sync_path(target):
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                conn.execute("PRAGMA journal_mode=DELETE")
            except Exception:
                pass
        chk = conn.execute("PRAGMA quick_check").fetchall()
        conn.close()
        is_ok = (len(chk) == 1 and str(chk[0][0]).lower() == "ok")
    except Exception:
        is_ok = False

    if is_ok:
        try:
            if not (os.environ.get("NESINE_ANDROID_MODE") == "1") and not (os.environ.get("NESINE_CLOUD_MASTER") == "1"):
                bk_path = _local_backup_db_path()
                os.makedirs(os.path.dirname(bk_path), exist_ok=True)
                need_bk = (not os.path.exists(bk_path)) or ((os.path.getmtime(target) - os.path.getmtime(bk_path)) > 1800)
                if need_bk:
                    tmp_bk = bk_path + ".tmp"
                    src_c = sqlite3.connect(target, timeout=20)
                    dst_c = sqlite3.connect(tmp_bk)
                    with dst_c:
                        src_c.backup(dst_c)
                    dst_c.close()
                    src_c.close()
                    os.replace(tmp_bk, bk_path)
        except Exception:
            pass
        return True

    # Bozuk veritabanı tespit edildi -> en güncel sağlıklı yedekten otomatik kurtar!
    candidates = [
        _local_backup_db_path(),
        os.path.join(WORKSPACE_DIR, "NesineProAndroid", "app", "src", "main", "assets", "seed_match_history.db"),
    ]
    best_src = None
    best_mtime = -1.0
    for cand in candidates:
        if not cand or not os.path.exists(cand) or os.path.getsize(cand) < 4096:
            continue
        try:
            cc = sqlite3.connect(f"file:{cand}?mode=ro", uri=True, timeout=10)
            cchk = cc.execute("PRAGMA quick_check").fetchall()
            cc.close()
            if len(cchk) == 1 and str(cchk[0][0]).lower() == "ok":
                mt = os.path.getmtime(cand)
                if mt > best_mtime:
                    best_mtime = mt
                    best_src = cand
        except Exception:
            pass

    if best_src:
        import shutil
        ts_tag = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        try:
            shutil.move(target, f"{target}.corrupt_{ts_tag}")
        except Exception:
            pass
        for suf in ("-wal", "-shm", "-journal"):
            try:
                if os.path.exists(target + suf):
                    os.remove(target + suf)
            except Exception:
                pass
        shutil.copy2(best_src, target)
        try:
            rc = sqlite3.connect(target, timeout=20)
            if _is_cloud_sync_path(target):
                rc.execute("PRAGMA journal_mode=DELETE")
            rc.close()
        except Exception:
            pass
        print(f"[DB_SELF_HEAL] Bozuk SQLite kurtarıldı -> {best_src}")
        return True
    return False


def get_conn():
    conn = sqlite3.connect(DB_PATH, timeout=45)
    conn.row_factory = sqlite3.Row
    try:
        if _is_cloud_sync_path(DB_PATH):
            # Google Drive / OneDrive eşitleme klasöründe WAL split-brain bozulmasını önler!
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA busy_timeout=45000")
        else:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=30000")
    except Exception:
        pass
    return conn


def export_obsidian_report(title, markdown_body, filename=None):
    try:
        os.makedirs(OBSIDIAN_MAIN_DIR, exist_ok=True)
        if not filename:
            ts = datetime.datetime.now().strftime("%Y-%m-%d_%H%M")
            safe_title = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in title)
            filename = f"{ts}_{safe_title}.md"
        full_path = os.path.join(OBSIDIAN_MAIN_DIR, filename)
        with open(full_path, "w", encoding="utf-8") as f:
            f.write(markdown_body)
        return full_path
    except Exception:
        return ""
