# Bot durumu — 2026-12-21 12:51 UTC

Mod: DEMO (VST)
Bakiye: 113,175.37 USDT · bugün %+329.99 · başlangıçtan (19.12 17:56 UTC, 26,400.35) beri +86,775.02
Bot tuşu: açık
Sorun: yok
Sonucu beklenen giriş: cb1K97856806AVAX
Bitti: 21.12 12:48 [E] HOME SHORT +33.03 USDT · kâr zirveden geri veriyordu: zirve 61, şimdi 34 USDT (%35 geri verince çıkar)
Bitti: 21.12 12:39 [E] NCCOGOLD2USD SHORT -1,285.05 USDT · elle kapatıldı
Bitti: 21.12 11:57 [E] HOME SHORT -57.95 USDT · elle kapatıldı
Bitti: 21.12 11:55 [E] HOME SHORT -2,897.67 USDT · elle kapatıldı
Bitti: 21.12 11:17 [E] HOME SHORT -134.03 USDT · elle kapatıldı
Bitti: 21.12 09:02 [I] APR LONG +36.12 USDT · stop (kârda çekilmişti)
Bitti: 21.12 05:46 [I] AAVE SHORT +42.69 USDT · stop (kârda çekilmişti)
Bitti: 20.12 13:35 [I] EVAA SHORT -68.33 USDT · YZ kapattı: Fiyat 0,4877 direncinin üstüne geçti; dirençten tepki beklentisi gerçekleşmedi. Fikir bozuldu, zarar yaklaşık 0,46R iken çıkıyoruz.
Bitti: 20.12 02:00 [I] TAO LONG +9.58 USDT · stop (kârda çekilmişti)
Bitti: 19.12 22:36 [I] SUI SHORT -76.62 USDT · YZ kapattı: Fiyat 0.6044 direncinin üstünde kaldı, tepki gelmedi ve 15 dakika yukarı; giriş gerekçesi bozuldu, fiyat stopa yaklaşıyor.

Traceback (most recent call last):
  File "/opt/tradingbot/deploy/durum.py", line 47, in <module>
    print("\n".join(rapor_satirlari(st, d, simdi)))
                    ~~~~~~~~~~~~~~~^^^^^^^^^^^^^^
  File "/opt/tradingbot/ai_islem.py", line 1434, in rapor_satirlari
    out.append(f"  YZ limit emir borsada: {c} {k['yon']} {k['giris']:g} · stop {k['stop']:g} · hedef {k['hedef']:g} · güven %{k['guven']}")
                                                                                ~^^^^^^^^
KeyError: 'stop'
