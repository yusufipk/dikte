"""Invented Turkish content for tests.render_ui: every name, text and number
here is made up. The Clock stands still, so the pictures say the same times
whenever they are taken."""

import datetime

from dikte.dictionary import AUTO, entry
from dikte.hub import Item


class Clock(datetime.datetime):
    """datetime.datetime with a clock that stands still."""

    @classmethod
    def now(cls, tz=None):
        return cls(2026, 11, 12, 10, 45, 20, tzinfo=tz)


DICTATION = (
    "Selam Elif, yarınki sunumun son halini paylaşıma açtım. Üçüncü slayttaki grafiği "
    "güncelledim, kapanış bölümünü de kısalttım. Bakabilirsen öğleden sonra birlikte son bir "
    "kez üzerinden geçelim.")
LONG_DICTATION = (
    "Bugünkü kullanıcı görüşmelerinden aklımda kalanlar: İlk iki kişi kurulumu sorunsuz tamamladı "
    "ama kısayolu nereden değiştireceğini bulamadı. Üçüncü kişi mikrofon seçimini atladı, bu yüzden "
    "ilk kaydı boş geldi.\n\nBence kurulumun sonunda kısa bir deneme kaydı isteyelim. Böylece "
    "mikrofon da kısayol da daha ilk dakikada denenmiş olur. Çarşamba gününe kadar bir taslak "
    "hazırlayıp ekiple paylaşacağım.")


def _spoken(ts, seconds, text, **more):
    return {"ts": f"2026-{ts}", "duration": seconds, "elapsed": 1.8, "mode": "",
            "text": text, "raw": text, **more}


def _asked(ts, question, answer):
    return _spoken(ts, 6.4, answer, mode="ask", raw=question, question=question,
                   assistant="claude")


def failed(ts, error, audio=""):
    return _spoken(ts, 21.3, "", failed=True, error=error, audio=audio)


def history(timeout, recording):
    """The history file's rows, oldest first. `timeout` is the error of the two
    failures; only the newer one still has its `recording`."""
    return [
        _spoken("10-28 16:20:11", 9.2, "Kargo takip numarasını müşteriye ilet, teslimat cuma günü."),
        failed("11-03 09:12:40", timeout),
        _spoken("11-09 18:05:02", 33.0, LONG_DICTATION, profile="E-posta"),
        _spoken("11-10 11:31:47", 12.5, "The meeting moved to Thursday at two. Could you update the invitation?",
                raw="Toplantı perşembe saat ikiye alındı, daveti günceller misin?",
                profile="E-posta", program="thunderbird", translate_to="en", translated=True),
        failed("11-11 14:48:09", timeout, recording),
        _spoken("11-11 17:22:30", 7.1, "Ekmek, süt, yarım kilo domates, bir de pil al."),
        _spoken("11-12 08:58:16", 15.9, "Günaydın, bugün evden çalışıyorum. Öğleden sonra ikiye kadar "
                "müsaitim, sonrasında dişçideyim.", profile="Sohbet", program="firefox", site="WhatsApp"),
        _asked("11-12 10:02:10", "Tarif defteri projesinde testler geçiyor mu, bir bakar mısın?",
               "Testleri çalıştırdım: 48 testin 47'si geçiyor. Kalan test, porsiyon sayısı sıfır "
               "girildiğinde hata bekliyor ama uygulama boş liste döndürüyor."),
        _asked("11-12 10:06:34", "Onu düzeltip bir de ne değiştirdiğini kısaca özetle.",
               "Düzelttim, 48 testin hepsi geçiyor.\n\nDeğişiklik tek dosyada: porsiyon sayısı "
               "sıfır ya da eksi olduğunda artık liste hesaplanmıyor, kullanıcıya uyarı gösteriliyor."),
        _spoken("11-12 10:41:05", 18.4, DICTATION, profile="E-posta", program="thunderbird"),
    ]


MINUTES = """## Özet

Mobil uygulamanın kasım sürümü konuşuldu. Yayın tarihi 24 Kasım olarak kaldı, bildirim ayarları bir sonraki sürüme bırakıldı.

## Kararlar

- Sürüm 24 Kasım Salı günü yayınlanacak.
- Bildirim ayarları aralık sürümüne ertelendi.
- Mağaza görselleri yenilenecek.

## Yapılacaklar

- **Deniz:** Giriş ekranındaki yazım hatasını düzeltecek (13 Kasım).
- **Mert:** Mağaza görsellerinin ilk taslağını hazırlayacak (17 Kasım).
- **Selin:** Test listesini güncelleyip ekiple paylaşacak (16 Kasım).

## Açık sorular

- Eski sürümü kullananlara e-posta gönderilecek mi?"""
MEETING_TRANSCRIPT = """[00:04] Selin: Herkes geldiyse başlayalım, önce yayın tarihine bakalım.
[00:11] Ekip: Bizim tarafta engel yok, 24 Kasım uygun.
[00:19] Selin: O zaman tarih kalıyor. Bildirim ayarları yetişiyor mu?
[00:27] Ekip: Yetişmez, aralık sürümüne bırakalım."""


def _met(base, minutes, title, status="done", error=""):
    return {"base": base, "ts": f"{base[:4]}-{base[4:6]}-{base[6:8]} {base[9:11]}:{base[11:13]}",
            "title": title, "duration": minutes * 60.0, "status": status, "error": error,
            "model": "google/gemini-3.5-flash"}


# Oldest first, like the file; the newest one has MINUTES as its document.
MEETINGS = (
    _met("20261029-150000", 62, "Üç aylık bütçe değerlendirmesi"),
    _met("20261105-110000", 24, "Yeni logo için geri bildirim"),
    _met("20261110-093000", 18, "", "failed", "OpenRouter hesapta kredi kalmadığını söylüyor (HTTP 402)."),
    _met("20261111-140000", 37, "Kasım sürümü planlama toplantısı"),
)

FILE_NAME = "podcast-bölüm-12.m4a"
FILE_SECONDS = 2536
FILE_TRANSCRIPT = """[00:00] Merhaba, Mutfak Sohbetleri'nin on ikinci bölümüne hoş geldiniz.
[00:05] Bu hafta ekşi mayayı konuşuyoruz, yani herkesin bir kere deneyip bıraktığı şeyi.
[00:12] Yanımda da on yıldır aynı mayayı besleyen bir konuk var.
[00:17] Hoş bulduk, mayanın adı bile var, ona Pamuk diyoruz.
[00:22] Önce en çok sorulan soruyla başlayalım: Maya neden kabarmıyor?
[00:28] Çoğu zaman mutfak soğuk oluyor. Yirmi dört derece civarı ideal.
[00:35] Bir de unun cinsi önemli, tam buğday mayayı daha hızlı uyandırır.
[00:41] Peki ne sıklıkla beslemek gerekiyor?
[00:44] Tezgahta duruyorsa her gün, buzdolabındaysa haftada bir yeterli."""

DICTIONARY = [
    entry("Kubernetes"), entry("tarif defteri", "Tarif Defteri"), entry("klod kod", "Claude Code", AUTO),
    entry("Selin Aksoy"), entry("piyer", "PR"), entry("Eskişehir", source=AUTO), entry("OpenRouter"),
]
MORE_WORDS = ("Mutfak Sohbetleri", "Obsidian", "Nextcloud", "Elif Yalın", "Hugging Face",
              "Kadıköy", "PipeWire", "Wayland")
PROFILES = [
    {"id": "eposta", "name": "E-posta", "apps": ["thunderbird", "kmail"], "sites": ["Gmail", "Outlook"],
     "style": {"formality": "formal", "brevity": "concise"},
     "instruction": "Selamlama ve kapanış cümlesini ayrı satıra yaz.", "translate_to": ""},
    {"id": "sohbet", "name": "Sohbet", "apps": ["telegram-desktop", "discord"], "sites": ["WhatsApp"],
     "style": {"formality": "casual", "punctuation": "minimal"}},
    {"id": "ingilizce", "name": "İngilizce yazışma", "apps": ["slack"], "sites": [],
     "style": {"formality": "neutral"}, "translate_to": "en"},
]

MICROPHONES = [("mic-usb", "USB Mikrofon Mono"), ("mic-webcam", "Web Kamerası Analog Stereo")]
OUTPUTS = [("out-headset", "Kulaklık Analog Stereo"), ("out-hdmi", "HDMI Dijital Stereo")]

_MB = 1000 * 1000
WHISPER_MODELS = [Item(f"ggml-{name}.bin", "", size * _MB, "") for name, size in (
    ("tiny", 78), ("base", 148), ("small-q5_1", 190), ("small", 488), ("medium-q5_0", 539),
    ("large-v3-turbo-q5_0", 574), ("large-v3-q5_0", 1081), ("large-v3-turbo", 1624), ("large-v3", 3095))]
LLM_MODEL = "gemma-4-E2B-it-Q4_K_M.gguf"
LLM_MODELS = [Item(LLM_MODEL, "", 3110 * _MB, ""),
              Item("gemma-4-E2B-it-Q8_0.gguf", "", 4970 * _MB, "")]

SELECTION = ("Merhaba, geçen hafta konuştuğumuz teklifle alakalı olarak size dönüş yapmak istedim. "
             "Şartlar bizim için uygun, sözleşmeyi gönderirseniz bu hafta içinde imzalayabiliriz.")
REWRITE = "Merhaba, teklifinizi kabul ediyoruz. Sözleşmeyi gönderirseniz bu hafta imzalarız."
ANSWER = ("Gönderen taraf teklifi kabul ediyor ve sözleşmeyi bekliyor. Sizden istenen tek şey "
          "sözleşmeyi göndermeniz; imza için bu haftayı hedefliyorlar.")
