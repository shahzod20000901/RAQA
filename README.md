# RAQA — realtime xavfsizlik monitoringi

Hikvision kameralari uchun realtime platforma: **yong'in, tutun, kaska va odam**
aniqlash, har bir kamera uchun alohida model/class/confidence tanlash, ovozli
signallar, rol asosidagi kirish va CPU/GPU/RAM monitoringi.

## Tez ishga tushirish

```bash
git clone https://github.com/shahzod20000901/RAQA.git
cd RAQA
chmod +x run.sh
./run.sh
```

Brauzer: **http://localhost:8001**

### Boshlang'ich hisoblar

| Rol | Login | Parol |
| --- | --- | --- |
| Superadmin | `admin` | `admin123` |
| Kuzatuvchi | `viewer` | `viewer123` |

> Birinchi kirishdan keyin **Sozlamalar → O'z parolingizni o'zgartirish**
> orqali parolni almashtirish tavsiya etiladi.

> **Modellar Git LFS orqali saqlanadi.** `git clone` dan oldin
> [Git LFS](https://git-lfs.com) o'rnating va `git lfs install` ni bajaring.
> Avval klonlagan bo'lsangiz: `git lfs pull`.

## Imkoniyatlar

- **Hikvision**: foydalanuvchi faqat IP, login va parolni kiritadi. RTSP manzil
  avtomatik yasaladi:
  `rtsp://LOGIN:PAROL@IP:554/Streaming/Channels/101`
- **Per-camera sozlash**: model, detection classlari va confidence threshold
  har bir kamera uchun alohida.
- **Barqaror oqim**: uzluksiz capture thread + alohida inference thread.
  Inference sekinlashsa eski kadrlar tashlanadi, kechikish yig'ilmaydi.
- **Modellar**: `fire_smoke` (`best.pt`), `kaska` (`kaska.pt`) va `person`
  (`person.pt`). Yangi `.pt` / `.onnx` modelni frontenddan yuklash mumkin.
- **Alertlar**:
  - Yong'in yoki tutun **3 sekund uzluksiz** aniqlansa signal;
  - kaskasiz holat aniqlansa signal;
  - odamlar soni belgilangan chegaradan (default 5) oshsa signal.
  - Har bir qoida uchun va har bir model uchun alohida audio biriktirish.
- **Webhook**: har bir model uchun bir nechta tashqi tizim biriktiriladi.
  Hodisa tasdiqlangach klip URL bilan `POST` yuboriladi:
  `{"url": "<klip>", "message": "<kamera IP/nomi>", "cameraId": "<jonli oqim>", "status": 1}`.
  URL, bazaviy manzil, status, cooldown, timeout, message va qo'shimcha
  JSON fieldlar frontenddan dinamik sozlanadi.
- **Video**: olov yoki odamlar to'planishi detection bo'lganda 8 sekundlik
  video saqlanadi va tayyor bo'lgach webhookga klip URL yuboriladi. Videolar
  **10 kun** saqlanadi va keyin avtomatik o'chiriladi.
- **Audio**: foydalanuvchi MP3/WAV/OGG/M4A/AAC/WEBM yuklaydi. Alert faol
  bo'lganda audio loopda ishlaydi, holat yo'qolsa to'xtaydi. Audio yuklanmagan
  bo'lsa brauzer standart beep signalini chiqaradi.
- **Rollar**:
  - `superadmin` — barcha bo'limlar va o'zgartirishlar;
  - `viewer` — faqat Bosh sahifa va Kameralarni ko'rish (read-only).
- **Resurslar**: CPU, GPU, RAM, GPU xotirasi, harorat, quvvat, jarayon va
  inference FPS real vaqtda 1 sekundlik yangilanish bilan.
- **Swagger**: `/docs` va `/openapi.json` superadmin uchun. Sidebar'dagi
  **API** bo'limi Swagger'ni ichida ko'rsatadi.
- **Dashboard**: snapshotlar (MJPEG emas), faol alertlar va hodisalar tarixi.
  Jonli MJPEG faqat **Kameralar** bo'limida.

## Hikvision kamera qo'shish

**Kameralar → Hikvision kamera qo'shish** formasida:

| Maydon | Misol |
| --- | --- |
| IP manzil | `192.168.1.64` |
| Login | `admin` |
| Parol | kamera paroli |

Ixtiyoriy: nom, kanal (`101` — asosiy oqim, `102` — sub-stream), model,
detection classlari va confidence threshold.

### Uzoq (kichik) obyektlar rejimi

Uzoqdagi kichik obyektlarni aniqlash uchun kamera sozlamalarida
**Uzoq obyekt rejimi** tanlanadi:

| Qiymat | Ma'nosi | Taxminiy inference |
| --- | --- | --- |
| `O'chirilgan` | oddiy, butun kadr bir marta | eng tez |
| `2×2` | kadr 4 bo'lakka bo'linadi + butun kadr | o'rtacha |
| `3×3` | kadr 9 bo'lakka bo'linadi + butun kadr | eng sekin, eng sezgir |

Rejim yoqilganda kadr 1920 px gacha saqlanadi (`STREAM_WIDTH_FAR`) va
bo'laklar bitta batch'da tahlil qilinadi, natijalar NMS bilan birlashtiriladi.
`Inference o'lchami` (640 / 960 / 1280 px) aniqlik va tezlikni boshqaradi —
uzoq obyektlar uchun `960` yoki `1280` tavsiya etiladi.

- Port standart `554`; kerak bo'lsa IP bilan yozing: `192.168.1.64:8554`
- Login/parol URL-encode qilinadi.
- Parol API javobida maskalanadi: `rtsp://admin:••••@...`
- Kamera uzilsa avtomatik qayta ulanadi; muvaffaqiyatsiz bo'lsa holat va
  sabab kartada ko'rinadi.

## Modellar

`models/` papkasida:

| ID | Fayl | Classlar |
| --- | --- | --- |
| `fire_smoke` | `best.pt` | `fire`, `other`, `smoke` |
| `kaska` | `kaska.pt` | `Kaskasiz`, `kaska`, `person` |
| `person` | `person.pt` | `person` (COCO modelidan faqat odam) |

Yangi model **Modellar** bo'limidan yuklanadi. Yuklangach uning classlari
avtomatik o'qiladi va kamera sozlamalarida tanlash mumkin bo'ladi.

## Ovozli signallar

1. **Sozlamalar → Audio signallar** bo'limida fayl yuklang.
2. Har bir qoida uchun standart audio yoki model bo'yicha alohida audio
   tanlang.
3. Brauzerda yuqori o'ng burchakdagi **🔊** tugmasini bosing — brauzerlar
   foydalanuvchi harakatisiz audio ijro etishga ruxsat bermaydi.

Alert audio faol holat davomida loopda yangraydi va holat tozalanganda
avtomatik to'xtaydi.

## Muhim API endpointlar

To'liq ro'yxat va sinab ko'rish: **`/docs`** (superadmin).

| Metod | Endpoint | Vazifa |
| --- | --- | --- |
| POST | `/api/auth/login` | Kirish (HttpOnly session cookie) |
| POST | `/api/auth/logout` | Chiqish |
| GET | `/api/auth/me` | Joriy foydalanuvchi |
| GET | `/api/cameras` | Kameralar va holat |
| POST | `/api/cameras` | Hikvision kamera qo'shish |
| PATCH | `/api/cameras/{id}` | Nom/model/class/conf/imgsz/tiling tahrirlash |
| DELETE | `/api/cameras/{id}` | O'chirish |
| POST | `/api/cameras/{id}/reconnect` | Qayta ulash |
| GET | `/api/cameras/{id}/stream` | MJPEG jonli oqim |
| GET | `/api/cameras/{id}/snapshot` | JPEG snapshot |
| GET | `/api/models` | Modellar, classlar va webhooklar |
| POST | `/api/models` | Yangi model yuklash |
| PATCH | `/api/models/{id}` | Model webhooklarini saqlash |
| DELETE | `/api/models/{id}` | Yuklangan modelni o'chirish |
| GET | `/api/audio` | Audio ro'yxati |
| POST | `/api/audio` | Audio yuklash |
| DELETE | `/api/audio/{id}` | Audio o'chirish |
| GET | `/api/settings` | Alert qoidalari |
| PUT | `/api/settings` | Alert qoidalarini saqlash |
| GET | `/api/alerts/active` | Faol alertlar + audio URL |
| GET | `/api/events` | Hodisalar tarixi |
| GET | `/api/events/{id}/video` | Hodisa 8 sekundlik videosi |
| GET | `/api/events/{id}/snapshot` | Hodisa snapshoti |
| GET | `/clips/{filename}` | Tashqi tizim uchun klip (public, `PUBLIC_MEDIA_TOKEN`) |
| GET | `/stream/{cam_id}` | Tashqi tizim uchun MJPEG oqim (public, token bilan) |
| DELETE | `/api/events` | Tarixni tozalash |
| GET | `/api/resources` | CPU/GPU/RAM realtime |
| GET/POST/DELETE | `/api/users` | Foydalanuvchilar (superadmin) |
| GET | `/health` | Servis holati |

## Saqlash va xavfsizlik

| Fayl | Mazmun | Ruxsat |
| --- | --- | --- |
| `cameras.json` | Kamera manzillari (parol bilan) | `600` |
| `users.json` | PBKDF2 password hash | `600` |
| `settings.json` | Alert qoidalari | `600` |
| `audio.json` | Audio metadata | `600` |
| `uploads/audio/` | Yuklangan audio fayllar | — |
| `history/events.json` | Hodisalar | `600` |
| `history/snapshots/` | Hodisa snapshotlari | — |
| `history/videos/` | 8 sekundlik videolar (10 kun) | — |

- Sessiya HttpOnly cookie orqali; tokenlar server xotirasida.
- Parollar PBKDF2-HMAC-SHA256 (220 000 iteratsiya) bilan saqlanadi.
- API javoblarida kamera paroli maskalanadi.
- `viewer` uchun o'zgartirish endpointlari server tomonda `403` qaytaradi.
- `/clips` va `/stream` tashqi integratsiya uchun ochiq; `PUBLIC_MEDIA_TOKEN`
  o'rnatilsa, ular faqat `?token=...` bilan ishlaydi.
- `.gitignore` runtime JSON, `uploads/` va modellarni istisno qiladi.

## Sozlamalar (env)

| Env | Default | Izoh |
| --- | --- | --- |
| `PORT` | `8000` | Server porti |
| `SESSION_TTL` | `43200` | Sessiya umri (sekund) |
| `SUPERADMIN_USERNAME` | `admin` | Default admin logini |
| `SUPERADMIN_PASSWORD` | `admin123` | Default admin paroli |
| `VIEWER_USERNAME` | `viewer` | Default kuzatuvchi logini |
| `VIEWER_PASSWORD` | `viewer123` | Default kuzatuvchi paroli |
| `STREAM_WIDTH` | `1280` | Stream/inference kengligi |
| `JPEG_QUALITY` | `82` | MJPEG sifat |
| `INFER_IMGSZ` | `640` | YOLO inference o'lchami |
| `HIKVISION_CHANNEL` | `101` | Default kanal |
| `HIKVISION_PORT` | `554` | Default RTSP port |
| `EVENT_VIDEO_DURATION` | `8` | Alert video davomiyligi (sekund) |
| `EVENT_VIDEO_RETENTION_DAYS` | `10` | Video saqlash muddati (kun) |
| `VIDEO_CLEANUP_INTERVAL` | `3600` | Eski videolarni tekshirish oralig'i (sekund) |
| `WEBHOOK_COOLDOWN` | `30` | Default webhook throttle (sekund, model sozlamasida o'zgaradi) |
| `WEBHOOK_TIMEOUT` | `5` | Default webhook HTTP timeout (sekund) |
| `PUBLIC_BASE_URL` | — | Klip/stream uchun tashqi bazaviy URL (masalan `http://192.168.1.10:8001`) |
| `PUBLIC_MEDIA_TOKEN` | — | `/clips` va `/stream` uchun ixtiyoriy token |

## Texnik tuzilma

```text
app.py            FastAPI, auth, API, Swagger
auth.py           users, rollar, sessiyalar
cameras.py        capture + inference threadlar, kamera manager
model_registry.py model yuklash, classlar, per-camera inference
alerts.py         davomiylik qoidalari, alertlar, eventlar, snapshot, video retention
webhooks.py       model detectionlarini tashqi tizimlarga yuborish
settings_store.py alert qoidalari
audio_store.py    audio yuklash/saqlash
resources.py      psutil + nvidia-smi monitoring
config.py         sozlamalar, Hikvision URL builder, class aliaslar
static/           SPA: login, sidebar, dashboard, kameralar, modellar,
                  resurslar, sozlamalar, API
models/           best.pt, kaska.pt, person.pt
```

## Eslatmalar

- RTSP uchun FFMPEG TCP transport, `nobuffer`, `low_delay`, qisqa timeoutlar
  qo'llaniladi.
- Bir xil kamera ikki marta qo'shilmaydi (`409`).
- `confidence` 5%–95% oralig'ida; default 25%.
- Uzoq obyekt rejimi (`tiling`) va `imgsz` har bir kamera uchun alohida
  saqlanadi (`cameras.json`). `INFER_IMGSZ` — global default, `TILE_OVERLAP`
  va `TILE_NMS_IOU` — bo'laklarni birlashtirish sozlamalari.
- GPU bo'lmasa model CPU'da ishlaydi (sekinroq).
- Kameralar soni ortishi bilan GPU utilization va inference FPS Resurslar
  bo'limida darhol ko'rinadi.
