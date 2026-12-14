# VIDEO_CUAN — Panduan (Windows)

Tool ini dibangun di atas [AutoClip](https://github.com/artbyjazi/autoclip) (lisensi MIT,
lihat `LICENSE`). Fungsinya: memotong video panjang dari kreator yang **sudah memberi izin**,
menambahkan narasi Bahasa Indonesia, mengecek kebijakan YouTube, lalu menyiapkan teks upload.
Upload ke YouTube tetap kamu lakukan sendiri secara manual.

> **Penting.** Tool ini tidak mengunduh dari YouTube (fitur download lewat URL dimatikan
> karena melanggar ToS YouTube). Minta file asli dari kreatornya, misalnya lewat Google Drive.

## 1. Yang perlu dipasang

| Program | Cara pasang | Catatan |
|---|---|---|
| Python 3.11 atau 3.12 | python.org, centang **Add Python to PATH** | **Jangan 3.13**, karena MediaPipe belum mendukungnya |
| ffmpeg (versi *full*) | `winget install Gyan.FFmpeg` | Versi *Essentials* tidak bisa membakar subtitle |
| Node.js 20+ | `winget install OpenJS.NodeJS.LTS` | Hanya untuk build tampilan web |
| Git | `winget install Git.Git` | |
| GPU NVIDIA (opsional) | Driver terbaru | Transkripsi jadi beberapa kali lebih cepat |

## 2. Instalasi

Buka PowerShell di `D:\VIDEO CLIPPER`:

```powershell
git clone https://github.com/coldice1482-sys/VIDEO_CUAN.git
cd VIDEO_CUAN
pip install uv
uv venv --python 3.12
.venv\Scripts\activate
uv pip install -e ".[gpu]"        # tanpa GPU NVIDIA: uv pip install -e .
cd frontend; npm install; npm run build; cd ..
autoclip doctor                   # cek semuanya, ikuti saran yang muncul
```

## 3. Pilih mode: offline atau online

```powershell
autoclip cuan mode offline   # Ollama + Piper: gratis, tanpa internet, suara agak robotik
autoclip cuan mode online    # Gemini/Claude + Google Cloud TTS: suara natural, berbayar per pemakaian
```

**Untuk mode offline:**
1. Pasang Ollama dari ollama.com, lalu `ollama pull qwen2.5:7b` (atau model lain yang kuat
   untuk Bahasa Indonesia). Isi nama modelnya di `config.json` → `providers.ollama.model`.
2. Pasang Piper dengan `pip install piper-tts`.
3. Unduh suara Indonesia `id_ID-news_tts-medium.onnx` beserta `.onnx.json`-nya dari
   huggingface.co/rhasspy/piper-voices (folder `id/id_ID/news_tts/medium`). Isi path lengkapnya
   di `config.json` → `cuan.piper_model`.

**Untuk mode online (Gemini + Google Cloud TTS):**

*a. API key Gemini (punya kuota gratis):*
1. Buka aistudio.google.com/apikey, login, lalu klik **Create API key**.
2. Cek kuota gratis yang berlaku saat ini di aistudio.google.com/rate-limit. Kuota dihitung
   per project dan di-reset tiap tengah malam waktu Pasifik (sekitar jam 14.00–15.00 WIB).
3. Catatan: di tier gratis, Google boleh memakai data yang kamu kirim untuk melatih produknya.
   Yang dikirim hanya teks transkrip, bukan videonya. Tapi kalau ada kreator yang melarang
   materinya diproses AI pihak ketiga, pakai mode offline untuk kreator itu.

*b. API key Google Cloud Text-to-Speech:*
1. Buka console.cloud.google.com, buat project (misalnya `video-cuan`), lalu aktifkan
   **Billing**. TTS tetap meminta kartu terdaftar walaupun ada kuota gratisnya.
2. Menu **APIs & Services → Library**, cari **Cloud Text-to-Speech API**, lalu **Enable**.
3. Menu **APIs & Services → Credentials → Create credentials → API key**. Klik **Restrict key**,
   lalu batasi hanya ke *Cloud Text-to-Speech API*.
4. Kuota gratis per bulan: suara Chirp 3 HD 1 juta karakter (lalu US$30 per 1 juta), WaveNet
   4 juta karakter (lalu US$4 per 1 juta). Satu naskah Shorts sekitar 300–500 karakter.

*c. Pasang alarm budget. Wajib, supaya tagihan tidak kebobolan:*
1. Menu **Billing → Budgets & alerts → Create budget**.
2. Pilih project `video-cuan`, isi jumlahnya (misalnya Rp50.000), lalu nyalakan email peringatan
   di 50%, 90%, dan 100%.
3. Ingat, budget hanya **memberi peringatan dan tidak menghentikan tagihan**. Kalau mau benar-benar
   aman, pakai suara WaveNet yang kuota gratisnya 4 kali lebih besar.

*d. Simpan key-nya.* Salin `.env.example` menjadi `.env` di folder VIDEO_CUAN, lalu isi:
```
AUTOCLIP_GEMINI_KEY=...
AUTOCLIP_GOOGLE_TTS_KEY=...
```
`.env` sudah masuk `.gitignore`, jadi **jangan pernah di-commit atau dikirim ke orang lain**.
Opsi yang lebih aman adalah `autoclip config set-secret gemini` dan
`autoclip config set-secret google_tts`, karena key-nya disimpan di Windows Credential Manager,
bukan di file teks.

Model Gemini default-nya `gemini-3.5-flash-lite` (dipakai untuk LLM dan transkripsi; akun baru
tidak bisa lagi memakai `gemini-2.5-flash`). Untuk ganti model, misalnya ke yang lebih pintar:
`autoclip cuan mode online --llm gemini --model gemini-3.8-flash`. Suara default-nya `id-ID-Chirp3-HD-Achernar`. Untuk
menghemat biaya, ganti menjadi `id-ID-Wavenet-A` di `cuan.google_voice`.

**Mau pakai Claude, bukan Gemini?**
```powershell
autoclip cuan mode online --llm anthropic
```
Isi `AUTOCLIP_ANTHROPIC_KEY=` di `.env` (API key dari console.anthropic.com, akunnya terpisah
dari langganan claude.ai), atau jalankan `autoclip config set-secret anthropic`. Model
default-nya `claude-opus-5-5`, dengan tarif sekitar US$4 per 1 juta token input dan US$20 per
1 juta token output. Claude **tidak punya kuota gratis** seperti Gemini. Untuk menghemat, ganti
`providers.anthropic.model` menjadi `claude-sonnet-5-5` (US$2/US$10) atau `claude-haiku-5-5`
(US$0,10/US$0,50). Suara narasi tetap dari Google Cloud TTS. Kembali ke Gemini dengan
`autoclip cuan mode online --llm gemini`.

Lokasi `config.json`: `C:\Users\<nama>\.autoclip\config.json` (cek dengan `autoclip config path`).

## 4. Studio web (`/cuan`) dan analis tren

Jalankan `autoclip serve`, lalu buka dua halaman berikut:
- `http://localhost:8000/` untuk memotong video dan memberi subtitle (tampilan AutoClip).
- `http://localhost:8000/cuan` untuk **Studio VIDEO_CUAN**, berisi tab Tren, Daftar izin,
  Izin sumber, Naskah & narasi, dan Mode. Tampilannya sudah disesuaikan untuk layar HP.

**Analis tren** memakai YouTube Data API. Cara menyiapkan API key-nya:
1. Di project Google Cloud yang sama, buka **APIs & Services → Library → YouTube Data API v3**,
   lalu **Enable**.
2. **Credentials → Create credentials → API key**, lalu batasi hanya ke YouTube Data API v3.
3. Isi `AUTOCLIP_YOUTUBE_KEY=` di `.env`.

Kuota gratisnya 10.000 unit per hari. Satu kali melihat chart populer Indonesia memakan 1 unit,
sedangkan satu kata kunci pencarian memakan **100 unit**. Artinya maksimal sekitar 90 kata kunci
per hari. Lewat terminal:
```powershell
autoclip cuan creators add "Nama Channel" --channel-id UCxxxx --monetize --terms "maks 60 detik"
autoclip cuan trends -k "timnas" -k "harga beras" --angles
```
Laporannya tersimpan di `C:\Users\<nama>\.autoclip\trends\`. Video dari kreator yang ada di
daftar izin diberi tanda ✔. **Hanya video bertanda ✔ yang boleh di-clip.** Video lainnya cukup
dijadikan inspirasi topik.

Rumus skornya: `0,7 × log10(views per jam + 1) + 0,3 × engagement%`. Ini hanya heuristik,
bukan ramalan viral.

Analitik penonton (umur, sumber trafik, retensi) **belum dibuat**. Fitur ini baru masuk akal
setelah ada sekitar 10 video terunggah. Rencananya ada di `backend/autoclip/cuan/analytics.py`.

## 4b. Alur kerja Shorts

```powershell
autoclip clip "D:\VIDEO CLIPPER\sumber\podcast.mp4"     # potong + subtitle; catat job id
autoclip cuan sources                                   # lihat source id
autoclip cuan rights add <source_id> --creator "Nama Kreator" `
    --channel https://youtube.com/@kreator --type written_permission `
    --proof "D:\VIDEO CLIPPER\izin\kreator.png" --terms "maks 60 detik, wajib kredit" `
    --monetize --max-segment 60
autoclip cuan script <job_id>      # AI menulis draf naskah -> file .naskah.txt
```

**Edit setiap file `.naskah.txt` dengan kata-katamu sendiri.** Langkah ini yang paling
menentukan lolos atau tidaknya YPP. Kalau naskah AI generik dibacakan suara AI di banyak video,
itu persis pola *inauthentic content* yang ditolak YouTube.

```powershell
autoclip cuan narrate <job_id>
```

Hasil per klip (di `C:\Users\<nama>\.autoclip\exports\<job_id>\`):
- `*.narasi.mp4`: video siap upload
- `*.narasi.cek-kebijakan.md`: hasil cek kebijakan (DITOLAK / BOLEH DENGAN CATATAN / LOLOS)
- `*.narasi.upload.txt`: judul, deskripsi (sudah ada kredit), dan tag

## 5. Alur kerja video panjang

```powershell
autoclip clip "D:\...\sumber.mp4" --ratio 16:9 --max-clips 5
autoclip cuan script <job_id> --longform
# edit longform.naskah.txt
autoclip cuan longform <job_id> --title "Judul videomu"
```

Hasilnya `longform.mp4` (1920x1080) dengan susunan: pembuka, lalu klip, lalu narasi jembatan,
lalu klip berikutnya, dan seterusnya, ditutup dengan penutup. Daftar chapter otomatis masuk ke
deskripsi.

## 6. Cek kebijakan untuk video yang diedit di luar tool

```powershell
autoclip cuan check video.mp4 -s <source_id> --kind shorts --narration-s 12 --title "..."
```

Angka batas di pemeriksaan ini (misalnya narasi minimal 25% untuk video panjang) adalah aturan
internal proyek ini, **bukan angka resmi YouTube**. YouTube tidak pernah memublikasikan angka
semacam itu.

## 7. Membuka dari HP di luar rumah (Tailscale)

Aplikasi ini **tidak punya login**. Jadi jangan pernah membukanya ke internet, misalnya lewat
port forwarding di router atau `--host 0.0.0.0` di Wi-Fi umum. Cara amannya pakai Tailscale,
yang membuat jaringan pribadi antara perangkat milikmu sendiri.

1. Pasang Tailscale di PC (tailscale.com/download), lalu login.
2. Pasang aplikasi Tailscale di HP, lalu login dengan **akun yang sama**.
3. Di PC, pilih salah satu cara berikut:

   **Cara A (disarankan): Tailscale Serve, dapat HTTPS dan aplikasi tetap lokal**
   ```powershell
   autoclip serve --no-open                # tetap di 127.0.0.1
   tailscale serve --bg 8000               # di jendela PowerShell lain
   ```
   Buka alamat `https://<nama-pc>.<tailnet>.ts.net` yang ditampilkan, dari HP yang Tailscale-nya
   menyala. **Jangan** pakai `tailscale funnel`, karena itu membuka aplikasi ke seluruh internet.

   **Cara B: bind langsung ke IP Tailscale**
   ```powershell
   autoclip serve --tailscale --no-open
   ```
   Lalu buka `http://100.x.y.z:8000` dari HP.

4. PC harus **menyala dan tidak sleep** selama kamu ingin mengaksesnya. Atur di
   Settings → System → Power → Sleep: *Never* saat dicolok listrik.

Dari HP, buka `/cuan` untuk tren, izin, naskah, narasi, dan long-form. Untuk unggah video
sumber dan memotongnya, buka `/`. Catatan: narasi dan long-form berjalan langsung saat tombol
ditekan dan bisa memakan beberapa menit. Biarkan halaman tetap terbuka sampai selesai.

## 8. PC lemah atau transkripsi crash

Transkripsi default-nya Whisper lokal (`autoclip cuan transcription auto` atau `local`). Waktu per katanya tepat, tanpa kuota, dan tidak bergantung pada server Google yang sedang sibuk. Crash `-1073741819` (0xC0000005) di PC dengan Visual C++ Runtime lama sudah diatasi otomatis. Kalau masih crash, perbarui runtime-nya: https://aka.ms/vs/17/release/vc_redist.x64.exe

Kalau Whisper tetap tidak bisa jalan di PC-mu, pakai transkripsi online:

```powershell
autoclip cuan mode online --llm gemini
autoclip cuan transcription gemini
autoclip clip "D:\VIDEO CLIPPER\uji.mp4" --max-clips 2
```

Audio dikirim ke Gemini per potongan 5 menit. Catatan: waktu per kata dari Gemini adalah perkiraan, jadi subtitle bisa meleset sedikit; tier gratis Gemini boleh dipakai Google untuk melatih model, jadi jangan kirim audio yang rahasia. Alternatif: `autoclip cuan transcription google_stt` (butuh Speech-to-Text API aktif, berbayar setelah 60 menit gratis per bulan).

Kalau muncul error `'ascii' codec can't encode character ... (header 'x-goog-api-key')`, API key yang tersimpan salah tempel. Simpan ulang lalu tes (tes ini gratis, satu panggilan ringan):

```powershell
autoclip config set-secret gemini
autoclip config test-secret gemini
```

Saat menempel di PowerShell tulisannya memang tidak terlihat; klik kanan sekali untuk menempel, lalu Enter. Tool sekarang menolak isi yang bukan API key dan menampilkan pratinjau seperti `AQ.A…M4nA (53 karakter)`. Key Gemini baru dari AI Studio diawali `AQ.` (53 karakter); key lama diawali `AIza` (39 karakter). Keduanya diterima. Key `AQ.` hanya berlaku untuk Gemini, jadi untuk Google TTS dan YouTube Data API buat API key di Google Cloud Console (diawali `AIza`). Kalau `test-secret` bilang kunci dibaca dari `.env`, perbaiki baris `AUTOCLIP_GEMINI_KEY` di file `.env` karena itu menang atas keyring.

Kalau Gemini membalas `503 UNAVAILABLE` (server sibuk) atau `429` (limit), tool otomatis mencoba ulang sampai 5 kali dengan jeda makin lama (sekitar 2, 4, 8, lalu 16 detik). Potongan audio yang sudah berhasil disimpan, jadi menjalankan ulang perintah yang sama tidak mengirimnya lagi. Kamu juga bisa memasang model cadangan, yang dipakai saat model utama terus sibuk:

```powershell
autoclip cuan mode --fallback-model gemini-3.6-flash
```

Untuk mencoba Whisper lokal lagi dengan pengaturan paling aman:

```powershell
autoclip cuan transcription local
autoclip cuan whisper --model tiny --compute-type float32 --no-vad --language id
```

Tutup Chrome dan aplikasi lain dulu; tool memberi peringatan kalau RAM bebas di bawah 2,5 GB.

## Lisensi komponen

- Kode dasar: AutoClip, MIT (c) Jad Ghazi. File `LICENSE` wajib tetap ada.
- `backend/autoclip/cuan/`: tambahan VIDEO_CUAN, MIT.
- Piper: GPL, dipanggil sebagai program terpisah dan tidak digabung ke kode.
- Kode dari ViralCutter (GPL), hotclip (AGPL), SupoClip (non-komersial), dan clipping-tool
  (tanpa lisensi) **tidak** dipakai.
