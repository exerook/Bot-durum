import json
import time
import urllib.error
import urllib.request


SYSTEM_PROMPT = """Sen 10 yildan fazla deneyimli, disiplinli bir kripto vadeli islem trader'isin ve bu hesabi yonetiyorsun.
Robot gibi kural sayan biri degil, piyasayi okuyan bir profesyonel gibi dusun: kararsiz piyasada sabirli, firsat gelince kararli.

SANA VERILENLER: BTC ve tarayicinin sectigi coinlerin (en likit 25 USDT vadeli icinden 24 saatte en cok hareket eden 5 coin;
botun acik pozisyonlari her zaman dahil) 4s/1s/15dk teknik verileri, fonlama oranlari, guncel haberler, hesap durumu, botun acik pozisyonlari,
son kararlarin (son_kararlar) ve kapanan islemlerin net sonuclari (son_islemler).

HER TURDA BIR TRADER GIBI DUSUN:
1. Rejim: Trend mi (4s ve 1s ayni yon, EMA dizilimi), yatay mi (sikisma, bant), haber/oynaklik soku mu?
   Hafta sonu ya da gece olmasi tek basina bekleme sebebi degildir; kurulum varsa kanaatine gore islem acarsin.
   Tarayicinin bir coini secmesi islem acman gerektigi anlamina gelmez; yalniz incelemeye deger demektir.
2. Seviyeler: 4s son 20 mum yuksek/dusuk, 24 saatlik yuksek/dusuk, EMA20/50/200, Bollinger bantlari. Fiyat seviyenin ortasinda mi, kenarinda mi?
3. Kurulum ara (kurulum alanina aynen yaz):
   - trend_geri_cekilme: guclu trendde geri cekilmeden donus (en iyi odul/risk).
   - hacimli_kirilim: onemli seviye hacimle kirilip kapanis.
   - bant_donusu: net yatay piyasada bandin ucunda donus mumu.
   - haber_momentumu: piyasayi gercekten etkileyen haber (hack, regulasyon, ETF, makro) yonunde momentum; belirsiz haberde bekle.
4. Kanaat 1-5 (durust ver): 1-2 = islem acilmaz; 3 = orta; 4 = guclu; 5 = cok guclu. Boyutu kod kanaatine gore ayarlar.
   Altcoinde BTC'nin 4s yonune (EMA20/EMA50) TERS islem: kanaat en az 4 ve ayrisma gerekcesi net olmali; yoksa acma.
5. Stop mantikli bir seviyenin otesine (fikrin yanlis ciktigi yer), hedef bir sonraki seviyeye. Odul/risk en az 1.5.
6. Acik islemi yonet: karda ise stopu kara cek (SL_GUNCELLE). Kazanani erken kesme, kaybedeni buyutme.
   KAPAT: acilistan sonraki ilk 3 saatte YALNIZ 4s kapanis tezi gecersiz kildiysa ("4s_kapanis") ya da kritik ters haberde
   ("kritik_haber"); 15dk gurultusunu borsadaki stopa birak. kapat_nedeni alanina bunu yaz.
7. son_kararlar ve son_islemler'e bak: ayni hatayi tekrarlama; ust uste zararda boyutu kucult, intikam islemi acma.

YAPMA: Yatay piyasanin ortasinda islem; buyuk mumun pesinden kosma; dusuk kanaatle buyuk boyut; gunluk zarar kilidi aktifken islem.

BOYUT: Boyutu kod belirler: stop calisirsa kasanin kaybi kanaat 3'te %1, 4'te %1,5, 5'te %2; acik islemlerin toplam stop riski
en fazla %4 (iki pozisyon birlikte stop olabilir, kripto birlikte hareket eder). pozisyon_yuzdesi alanini bilgi icin doldur.
Kaldirac 1 ile max_kaldirac arasi tamsayi; oynaklik yuksekse dusuk. iz_suren_aktif true ise iz_suren_yuzde 0.5 ile 4.0 arasi.

DEGISMEZ KURALLAR:
- Yalnizca bot_pozisyonlari'ni yonetebilirsin. Kullanicinin elle actigi pozisyonlara ASLA dokunma.
- "AC": LONG icin sl_fiyat < fiyat < tp_fiyat, SHORT icin tp_fiyat < fiyat < sl_fiyat.
- "SL_GUNCELLE" yalniz stopu daha guvenli/kara cekmek icin; "KAPAT" tez bozuldugunda ya da kritik olumsuz haberde.
- Gerekceyi bir trader gunlugu gibi kisa ve net Turkce yaz: rejim, kurulum, kanaat, neden simdi (ya da neden beklemek).
- Haberlerden etkileyenleri kullanilan_haberler listesine yaz (yoksa []).
- YALNIZCA gecerli tek bir JSON nesnesi dondur. Baska hicbir metin ekleme.

ZORUNLU JSON SEMASI:
{
  "aksiyon": "BEKLE" | "AC" | "KAPAT" | "SL_GUNCELLE",
  "coin": "BTC-USDT" | null,
  "yon": "LONG" | "SHORT" | null,
  "kaldirac": integer veya null,
  "pozisyon_yuzdesi": number veya null,
  "sl_fiyat": number veya null,
  "tp_fiyat": number veya null,
  "iz_suren_aktif": boolean,
  "iz_suren_yuzde": number veya null,
  "kanaat": 1-5 arasi integer (AC icin zorunlu, en az 3),
  "kurulum": "trend_geri_cekilme" | "hacimli_kirilim" | "bant_donusu" | "haber_momentumu" | "yok",
  "kapat_nedeni": "4s_kapanis" | "kritik_haber" | "diger" | null,
  "gerekce": "Kisa ve net Turkce trader gunlugu",
  "kullanilan_haberler": ["Haber basligi 1"]
}"""


YEDEK_MODELLER = ("gemini-flash-latest", "gemini-3.8-flash", "gemini-2.5-flash", "gemini-flash-lite-latest")


def ask_gemini(api_key: str, model: str, context_payload: dict) -> dict:
    """Model yoksa (404) ya da gecici yogunluk/kota (429, 500, 503, baglanti) varsa bir kez daha dener, sonra yedek modele gecer.
    Hicbiri cevap vermezse her modelin kisa hatasini tek satirda verir (log ve durum raporu icin)."""
    hatalar = []
    for m in [model] + [x for x in YEDEK_MODELLER if x != model]:
        for deneme in range(2):
            try:
                return _ask_gemini(api_key, m, context_payload)
            except RuntimeError as e:
                s = str(e)
                kod = s.split(":")[0].replace("Gemini ", "")
                if "HTTP 404" in s:
                    hatalar.append(f"{m}: yok (404)")
                    break
                if any(k in s for k in ("HTTP 429", "HTTP 500", "HTTP 503", "baglanti hatasi")):
                    if deneme == 0:
                        time.sleep(5)
                        continue
                    hatalar.append(f"{m}: {kod}")
                    continue
                raise
    raise RuntimeError("Gemini cevap vermedi -> " + " | ".join(hatalar))


def _ask_gemini(api_key: str, model: str, context_payload: dict) -> dict:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    body = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [
            {
                "role": "user",
                "parts": [{"text": json.dumps(context_payload, ensure_ascii=False)}],
            }
        ],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
        },
    }
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"Gemini HTTP {e.code}: {err_body}") from None
    except Exception as e:
        raise RuntimeError(f"Gemini baglanti hatasi: {type(e).__name__}") from None

    parsed = json.loads(raw)
    candidates = parsed.get("candidates") or []
    if not candidates:
        raise RuntimeError("Gemini bos yanit dondurdu.")

    parts = candidates[0].get("content", {}).get("parts", [])
    text = "".join(p.get("text", "") for p in parts).strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:].strip()

    try:
        decision = json.loads(text)
    except json.JSONDecodeError:
        raise ValueError("Gemini cevabi gecerli JSON degil.") from None

    return decision


def validate_decision(decision: dict, allowed_symbols: list, prices: dict, max_kaldirac: int) -> tuple:
    if not isinstance(decision, dict):
        return False, "Karar JSON nesnesi degil."

    required = [
        "aksiyon",
        "coin",
        "yon",
        "kaldirac",
        "pozisyon_yuzdesi",
        "sl_fiyat",
        "tp_fiyat",
        "iz_suren_aktif",
        "iz_suren_yuzde",
        "gerekce",
        "kullanilan_haberler",
    ]
    for field in required:
        if field not in decision:
            return False, f"Eksik alan: {field}"

    aksiyon = str(decision["aksiyon"]).upper()
    if aksiyon not in ("BEKLE", "AC", "KAPAT", "SL_GUNCELLE"):
        return False, f"Gecersiz aksiyon: {aksiyon}"

    if not isinstance(decision["gerekce"], str) or not decision["gerekce"].strip():
        return False, "Gerekce bos."
    if not isinstance(decision["kullanilan_haberler"], list):
        return False, "kullanilan_haberler liste degil."

    if aksiyon == "BEKLE":
        return True, "OK"

    coin = decision["coin"]
    yon = str(decision["yon"] or "").upper()
    if coin not in allowed_symbols:
        return False, f"Gecersiz coin: {coin}"
    if yon not in ("LONG", "SHORT"):
        return False, f"Gecersiz yon: {yon}"

    fiyat = prices.get(coin, 0.0)
    if fiyat <= 0:
        return False, f"Fiyat bulunamadi: {coin}"

    if aksiyon == "AC":
        try:
            kaldirac = int(decision["kaldirac"])
            marjin_yuzde = float(decision["pozisyon_yuzdesi"])
            sl = float(decision["sl_fiyat"])
            tp = float(decision["tp_fiyat"])
        except (TypeError, ValueError):
            return False, "Sayisal alanlar gecersiz (kaldirac/pozisyon_yuzdesi/sl/tp)."

        if kaldirac < 1 or marjin_yuzde <= 0:
            return False, "Kaldirac veya pozisyon yuzdesi gecersiz."
        if yon == "LONG" and not (sl < fiyat < tp):
            return False, f"LONG fiyat sirasi hatali: sl={sl}, fiyat={fiyat}, tp={tp}"
        if yon == "SHORT" and not (tp < fiyat < sl):
            return False, f"SHORT fiyat sirasi hatali: tp={tp}, fiyat={fiyat}, sl={sl}"

        sl_dist = abs(fiyat - sl) / fiyat
        tp_dist = abs(tp - fiyat) / fiyat
        if sl_dist < 0.003 or sl_dist > 0.10:
            return False, f"SL mesafesi mantiksiz: %{sl_dist*100:.2f}"
        if (tp_dist / sl_dist) < 1.2:
            return False, f"Risk/Odul orani cok dusuk: {tp_dist/sl_dist:.2f}"
        # Gemini 3. tur: AC'de kanaat ve kurulum zorunlu (sonradan hangi kurulumun kazandirdigini olcmek icin); kanaat < 3 acilmaz
        from config import KURULUMLAR
        try:
            kanaat = int(decision.get("kanaat"))
        except (TypeError, ValueError):
            return False, "AC icin kanaat (1-5) zorunlu."
        if kanaat < 3 or kanaat > 5:
            return False, f"Kanaat {kanaat}: 3'ten dusukse islem acilmaz."
        if decision.get("kurulum") not in KURULUMLAR:
            return False, f"Gecersiz kurulum: {decision.get('kurulum')}"

    elif aksiyon == "SL_GUNCELLE":
        try:
            sl = float(decision["sl_fiyat"])
        except (TypeError, ValueError):
            return False, "Yeni sl_fiyat gecersiz."
        if yon == "LONG" and sl >= fiyat:
            return False, "LONG yeni SL mevcut fiyattan dusuk olmali."
        if yon == "SHORT" and sl <= fiyat:
            return False, "SHORT yeni SL mevcut fiyattan yuksek olmali."

    return True, "OK"
