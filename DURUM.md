# Bot durumu — 2026-12-22 00:07 UTC

Mod: DEMO (VST)
Bakiye: 63,380.64 USDT · bugün %+0.05 · başlangıçtan (21.12 21:22 UTC, 63,276.53) beri +104.11
Bot tuşu: açık
Sorun: yok
Açık: [K] AVAX-USDT SHORT 1929 adet · giriş 5.764 · stop 5.987 · hedef yok, stop peşinden geliyor · 21.12 12:51 UTC
Açık: [I] FOGO-USDT SHORT 3.09669e+06 adet · giriş 0.001272 · stop 0.00137 · hedef 0.00104 · 21.12 21:12 UTC
Açık: [I] HUMA-USDT SHORT 944600 adet · giriş 0.005148 · stop 0.00546 · hedef 0.00437 · 21.12 21:20 UTC
Sonucu beklenen giriş: cb1K97897911TRX
Bitti: 21.12 09:02 [I] APR LONG +36.12 USDT · stop (kârda çekilmişti)
Bitti: 21.12 05:46 [I] AAVE SHORT +42.69 USDT · stop (kârda çekilmişti)
Bitti: 20.12 13:35 [I] EVAA SHORT -68.33 USDT · YZ kapattı: Fiyat 0,4877 direncinin üstüne geçti; dirençten tepki beklentisi gerçekleşmedi. Fikir bozuldu, zarar yaklaşık 0,46R iken çıkıyoruz.
Bitti: 20.12 02:00 [I] TAO LONG +9.58 USDT · stop (kârda çekilmişti)
Bitti: 19.12 22:36 [I] SUI SHORT -76.62 USDT · YZ kapattı: Fiyat 0.6044 direncinin üstünde kaldı, tepki gelmedi ve 15 dakika yukarı; giriş gerekçesi bozuldu, fiyat stopa yaklaşıyor.

Traceback (most recent call last):
  File "/opt/tradingbot/deploy/durum.py", line 47, in <module>
    print("\n".join(rapor_satirlari(st, d, simdi)))
                    ~~~~~~~~~~~~~~~^^^^^^^^^^^^^^
  File "/opt/tradingbot/ai_islem.py", line 1513, in rapor_satirlari
    out.append(f"  YZ limit emir borsada: {c} {k['yon']} {k['giris']:g} · stop {k['stop']:g} · hedef {k['hedef']:g} · güven %{k['guven']}")
                                                                                ~^^^^^^^^
KeyError: 'stop'
