# 💰 Xarajatlar boti — serverga joylash

Bu papka GitHub va Render.com uchun tayyorlangan.

## Papkadagi fayllar

| Fayl | Nima qiladi |
|---|---|
| `bot.py` | Botning asosiy kodi |
| `database.py` | Xarajatlarni bazaga saqlash |
| `requirements.txt` | Kerakli kutubxonalar ro'yxati |
| `README.md` | Shu yo'riqnoma |

⚠️ Bot tokeni bu fayllarda **yo'q** va GitHub'ga yuklanmaydi. Token faqat Render sozlamalariga yoziladi.

## Render sozlamalari (Web Service)

| Maydon | Qiymat |
|---|---|
| Language | `Python 3` |
| Branch | `main` |
| Build Command | `pip install -r requirements.txt` |
| Start Command | `python bot.py` |
| Instance Type | `Free` |

**Environment Variables:**

| Key | Value |
|---|---|
| `BOT_TOKEN` | @BotFather bergan token |
| `ALLOWED_USERS` | Telegram ID raqamingiz |
| `DATABASE_URL` | Neon.tech bergan ulanish manzili (`postgresql://...`) |
| `PYTHON_VERSION` | `3.12.8` |

## Nega Neon bazasi kerak?

Render'ning bepul serverida disk har safar qayta ishga tushganda tozalanadi.
Shuning uchun xarajatlar Neon.tech'dagi bepul bazada saqlanadi — u yerda ular yo'qolmaydi.

## Uxlab qolmasligi uchun

UptimeRobot'da **HTTP(s)** monitor yarating, manzil — Render bergan havola
(`https://....onrender.com`), har **5 daqiqada** tekshirsin.

## Muhim

Bot serverda ishlayotganda kompyuterdagi botni (`start.bat` oynasini) **yopib qo'ying** —
bitta bot bir vaqtda ikki joyda ishlay olmaydi.
