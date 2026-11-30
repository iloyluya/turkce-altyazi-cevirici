# Türkçe Altyazı Çevirici

Videoları otomatik olarak Türkçeye çeviren, tamamen **çevrimdışı** çalışan bir web uygulaması.

- **Altyazı:** Konuşmayı yazıya döker, Türkçeye çevirir, `.srt` üretir ve videoya gömer.
- **Dublaj:** Çevrilen metni Türkçe olarak seslendirir ve videoya ekler.
- **Altyazı + dublaj:** İkisini birlikte yapar.

Kaynak dil otomatik olarak algılanır. Video dosyası yükleyebilir ya da bağlantı (URL) verebilirsiniz.

## Kullanılan teknolojiler

| Görev | Araç |
|---|---|
| Konuşmayı yazıya dökme | [faster-whisper](https://github.com/SYSTRAN/faster-whisper) |
| Çeviri | [Argos Translate](https://github.com/argosopentech/argos-translate) |
| Türkçe seslendirme | [Piper TTS](https://github.com/rhasspy/piper) |
| Video indirme | [yt-dlp](https://github.com/yt-dlp/yt-dlp) |
| Video/ses işleme | [FFmpeg](https://ffmpeg.org/) |
| Web arayüzü | FastAPI + Uvicorn |

## Kurulum (kaynak koddan)

Python 3.12 gerekir.

```bash
pip install -r requirements.txt
```

Ayrıca şunlar gerekir:

- **FFmpeg** (`PATH` üzerinde olmalı)
- **Piper** ve Türkçe ses modeli
- Argos Translate dil paketleri (ör. İngilizce → Türkçe; diğer diller İngilizce üzerinden çevrilir)

## Çalıştırma

```bash
cd app
python run_web.py
```

Uygulama 8080'den başlayarak ilk boş portu bulur ve tarayıcıyı otomatik olarak açar.

## Taşınabilir sürüm

Windows için kurulum gerektirmeyen bir sürüm de var. Python, FFmpeg, Piper ve modeller
paketin içinde geliyor, `BASLAT.bat` ile çalışıyor. Bu dosyalar çok büyük olduğu için
(~1,5 GB) repoya eklenmedi.

## Proje yapısı

```
app/
├── app.py        # FastAPI uygulaması (API uç noktaları)
├── pipeline.py   # İşleme hattı: indirme → yazıya dökme → çeviri → altyazı/dublaj
├── run_web.py    # Sunucuyu başlatır ve tarayıcıyı açar
└── static/
    └── index.html  # Web arayüzü
BASLAT.bat        # Taşınabilir sürüm için başlatıcı
```
