# streamunzip

> แตกไฟล์ `.zip` เกมขนาดใหญ่บนดิสก์ที่ใกล้เต็ม — อ่านทีละ chunk, เช็กพื้นที่ว่างตลอดเวลา, และ **คืนพื้นที่จาก archive ทีละไฟล์ที่ตรวจ CRC ผ่านแล้ว**

Python 3.9+ · ใช้แค่ standard library · ไม่มี dependency · รันได้ทันทีทั้ง macOS / Linux / Windows

```
$ streamunzip inspect game.zip -o ~/Games/MyGame
archive           : /Volumes/Data/game.zip
size on disk      : 20.0 GiB
entries           : 48 files, 0 directories
uncompressed      : 48.0 GiB (compressed 20.0 GiB, ratio 2.40x)
largest file      : data/pack_09.pak (6.0 GiB)
compression       : deflate x48
reverse-safe      : yes
free (archive vol): 40.0 GiB
free (dest vol)   : 40.0 GiB  (same filesystem: yes)
reserve kept free : 512.0 MiB
extra space needed: keep 48.0 GiB
                    reverse 28.0 GiB
verdict keep      : NOT ENOUGH SPACE
verdict reverse   : OK (recommended)

$ streamunzip extract game.zip -o ~/Games/MyGame
[ 42.1%] 20.2 GiB / 48.0 GiB  310.5 MiB/s  eta 1m31s  free 12.4 GiB  data/pack_03.pak
done — 48 files, 48.0 GiB extracted in 2m41s (305.2 MiB/s); skipped (already done): 0
archive removed   : 20.0 GiB reclaimed
lowest free space : 9.8 GiB
```

---

## Web UI (2026) — `streamunzip ui`

หน้าจอเดียวจบในเบราว์เซอร์ (เสิร์ฟจากตัวโปรแกรมเองบน `127.0.0.1` เท่านั้น ไม่มีข้อมูลออกจากเครื่อง):

```bash
streamunzip ui                 # เปิด http://127.0.0.1:8765/ และเด้งเบราว์เซอร์ให้
streamunzip ui --port 9000 --no-browser
```

| หน้าจอ | สิ่งที่เห็น |
|---|---|
| ![setup](docs/screenshots/01-ready.png) | **Setup** — เลือก .zip / โฟลเดอร์ปลายทางผ่าน file browser ในตัว, เลือกโหมด Reverse/Keep, ตั้ง reserve, **งบพื้นที่ดิสก์** (แท่ง stacked: ข้อมูลอื่น · archive · พื้นที่ที่ต้องใช้เพิ่ม · reserve · ว่างหลังเสร็จ) และคำตัดสินว่าพอไหมต่อโหมด |
| ![running](docs/screenshots/02-running.png) | **Mission control** — % ใหญ่, ความเร็ว/ETA, พื้นที่ว่างตอนนี้ + ต่ำสุดที่เคยเห็น (เปลี่ยนสีเตือนเมื่อใกล้ reserve), คืนพื้นที่แล้ว, live log จาก SSE |
| ![cancelled](docs/screenshots/03-cancelled.png) | **หยุดกลางทาง** — หยุดที่ chunk ถัดไป, `.part` ถูกลบ, งานถูกเก็บไว้กด “ทำงานต่อ” ได้ทันที |
| ![done](docs/screenshots/04-done.png) | **เสร็จแล้ว** — “แตกไฟล์เกมเสร็จแล้ว” พร้อมปุ่มเปิดโฟลเดอร์ให้เข้าไปรันเกม `.exe` เอง |

- **สถานะงานเป็นภาษาคน**: หัวข้อใหญ่บอกตลอดว่ากำลังทำอะไร — “กำลังแตกไฟล์เกม” (พร้อมบรรทัด “กำลังเขียนไฟล์เกมที่ 12 จาก 148 ลงดิสก์”), “กำลังตรวจสอบและปิดงาน”, “แตกไฟล์เกมเสร็จแล้ว”, “หยุดไว้กลางทาง”; ชื่อไฟล์ปัจจุบัน + ขนาดโชว์ใต้หลอด และ % ถูกใส่ในชื่อแท็บ/ทาสก์บาร์ด้วย (มองเห็นตอนสลับหน้าต่าง)
- **Disk guard แบบเรียลไทม์**: กราฟพื้นที่ว่างเทียบเส้น reserve และแจ้ง “ขาดอีก X” ก่อนเริ่ม
- **Resume อัตโนมัติ**: ถ้าเลือก archive ที่มี state ค้างอยู่ หน้าจอจะขึ้นแบนเนอร์ “ทำเสร็จแล้ว N ไฟล์” และเปิดสวิตช์ resume ให้
- **โหมดที่ใช้ไม่ได้ถูกอธิบายเป็นภาษาไทย** (เช่น archive กับปลายทางคนละ filesystem, layout ไม่ปลอดภัย, การบีบอัดไม่รองรับ) และสลับโหมดที่ใช้ได้ให้อัตโนมัติ
- **File browser ฝั่งเซิร์ฟเวอร์** (ไม่มีการอัปโหลดไฟล์) — วาง path ในช่องก็ได้ หรือกดเลือกจากรายการโฟลเดอร์/`.zip`
- ความปลอดภัย: bind `127.0.0.1` อย่างเดียว, ตรวจ `Host` header กัน DNS rebinding, POST ต้องมี header `X-StreamUnzip: 1`, CSP `script-src 'self'` (ไม่มี eval), ไม่มี dependency ภายนอก (HTML/CSS/JS ล้วน)
- API เดียวที่ UI ใช้ (`/api/state`, `/api/fs`, `/api/inspect`, `/api/start`, `/api/events` (SSE), `/api/job`, `/api/cancel`, `/api/reveal`, `/api/shutdown`) เปิดให้สคริปต์อื่นเรียกได้ด้วย

---

## แพ็กเป็นไฟล์เดียว (`.exe` / binary)

| ไฟล์ | สำหรับ |
|---|---|
| `streamunzip.exe` | Windows x64 (one-file console, ~7 MB) |
| `streamunzip` | macOS arm64 (~8 MB) |
| `python -m streamunzip` | ทุกแพลตฟอร์ม ไม่ต้อง build |

```bash
pip install pyinstaller
python packaging/build.py --clean     # → dist/streamunzip (Windows: dist\streamunzip.exe)
```

- **ดับเบิลคลิก** ไฟล์ที่ build แล้ว = เปิด UI ในเบราว์เซอร์ทันที (ไม่ต้องพิมพ์อะไร)
- **รันใน terminal** = CLI เดิมทุกคำสั่ง (`streamunzip extract ...`, `streamunzip inspect ...`, `streamunzip ui`)
- GitHub Actions (`.github/workflows/build-exe.yml`) build ให้อัตโนมัติทั้ง `windows-latest` และ `macos-latest` และแนบ artifact ชื่อ `streamunzip-win64` / `streamunzip-macos-arm64`
- ไฟล์ยังไม่ได้ code-sign: Windows SmartScreen อาจขึ้นเตือนครั้งแรก (More info → Run anyway), macOS ถ้าดาวน์โหลดจากเน็ตต้อง `xattr -d com.apple.quarantine streamunzip`

---

## ทำไมต้องมีตัวนี้

`unzip game.zip` ธรรมดาต้องมีพื้นที่ว่างเท่ากับ **ขนาดที่แตกออกทั้งก้อน** และถ้าดิสก์เต็มกลางคันจะเหลือไฟล์ครึ่ง ๆ หลายสิบ GB ให้เก็บกวาดเอง เครื่องมือนี้แก้ 3 จุด:

| ปัญหา | วิธีแก้ใน streamunzip |
|---|---|
| ต้องรอ/lib โหลดทั้ง archive | เปิดผ่าน index ของ central directory แล้วอ่าน+ถอดบีบอัด **ทีละ chunk (default 4 MiB)** หน่วยความจำคงที่ |
| ดิสก์เต็มค้างกลางทาง | `DiskGuard` เช็กพื้นที่ **ก่อนเริ่ม** (คำนวณ peak ที่ต้องใช้จริง) และ **ระหว่างเขียนทุก chunk** หยุดก่อนแตะ reserve (default 512 MiB) |
| archive กินพื้นที่ซ้อนกับไฟล์ที่แตกออก | โหมด `reverse` (ค่าเริ่มต้น) แตกจาก entry ท้ายสุดย้อนกลับ แล้ว `truncate` archive ทิ้งหลังตรวจ CRC ผ่านทีละไฟล์ — พื้นที่ถูกคืนทันที |

---

## ติดตั้ง / รัน

ไม่ต้องติดตั้งก็รันได้ (stdlib ล้วน):

```bash
git clone https://github.com/9nthanakritwork/streamunzip.git
cd streamunzip
PYTHONPATH=src python3 -m streamunzip --version
```

หรือติดตั้งเป็นคำสั่ง `streamunzip`:

```bash
python3 -m pip install -e .
streamunzip inspect game.zip -o ~/Games/MyGame
streamunzip extract game.zip -o ~/Games/MyGame
```

รันเทสต์ (37 tests, unittest ล้วน — รวม HTTP/SSE ของ web UI):

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

---

## วิธีใช้

### 1) ดูแผนก่อน (ไม่เขียนอะไรเลย)

```bash
streamunzip inspect game.zip -o ~/Games/MyGame
streamunzip extract game.zip -o ~/Games/MyGame --dry-run
```

### 2) แตกแบบคืนพื้นที่ทีละไฟล์ (ค่าเริ่มต้น)

```bash
streamunzip extract game.zip -o ~/Games/MyGame
# หรือระบุเอง
streamunzip extract game.zip -o ~/Games/MyGame --mode reverse --reserve 1G --chunk-size 8M
```

ข้อกำหนดของ `reverse` (ระบบเช็กให้และบอกเหตุผลถ้าทำไม่ได้):

- archive กับโพลเดอร์ปลายทางอยู่บน **filesystem เดียวกัน** (`st_dev` เดียวกัน) — ไม่งั้นการ truncate archive ไม่ได้คืนพื้นที่ให้ปลายทาง
- entry เรียงต่อกันไม่ทับซ้อนในไฟล์ (เช็กจาก local header offsets) — archive ปกติเป็นแบบนี้
- เป็น zip ธรรมดา ไม่เข้ารหัส และทุก entry เป็น `stored` หรือ `deflate`

### 3) แตกแบบเก็บ archive ไว้ (หรือลบตอนจบ)

```bash
streamunzip extract game.zip -o ~/Games/MyGame --mode keep
streamunzip extract game.zip -o ~/Games/MyGame --mode keep --delete-source
```

`--mode keep` ใช้ได้กับ zip ทุกแบบที่ถอดบีบอัดได้ด้วย stdlib (และจะหยุดพร้อมบอกชื่อ entry ถ้าเจอวิธีบีบอัดที่ยังไม่รองรับ) `--delete-source` จะลบ archive หลังจาก **ทุกไฟล์ตรวจ CRC ผ่านครบแล้วเท่านั้น**

### ตัวเลือกทั้งหมด

| option | ความหมาย |
|---|---|
| `-o, --dest DIR` | โพลเดอร์ปลายทาง (สร้างให้ถ้าไม่มี) |
| `--mode reverse\|keep` | `reverse` = คืนพื้นที่ archive ทีละไฟล์ (default), `keep` = เก็บ archive ไว้จนจบ |
| `--delete-source` | ใช้กับ `keep`: ลบ archive เมื่อตรวจครบทุกไฟล์ |
| `--reserve SIZE` | พื้นที่ที่ห้ามแตะ (default `512M`) |
| `--chunk-size SIZE` | ขนาดบัฟเฟอร์อ่าน/เขียนต่อครั้ง (default `4M`) |
| `--check-bytes SIZE` | เช็กพื้นที่ว่างทุก ๆ N ไบต์ที่เขียน (default `min(chunk-size, 4M)`) |
| `--dry-run` | พิมพ์แผน + ตัดสินว่าพอไหม แล้วจบโดยไม่เขียนไฟล์ |
| `--no-resume` | ไม่สนใจ state เดิม เริ่มใหม่ |
| `--quiet` | ไม่แสดง progress |
| `inspect -o DIR --reserve SIZE` | รายงาน contents / layout / พื้นที่ที่ต้องใช้ของทั้งสองโหมด |

`SIZE` รับ `512M`, `1.5GiB`, `2G`, `4096` (หน่วยเป็น binary: 1K = 1024)

### Exit codes

| code | ความหมาย | สิ่งที่เกิดขึ้นกับไฟล์ |
|---|---|---|
| 0 | สำเร็จ | ครบทุกไฟล์ ตรวจ CRC แล้ว |
| 1 | I/O error | ไฟล์ที่ทำเสร็จยังอยู่ รันซ้ำเพื่อ resume ได้ |
| 2 | `DiskLowError` (หรือ `--dry-run` แล้วพื้นที่ไม่พอ) | `.part` ถูกลบ, ไฟล์ที่ตรวจแล้วเก็บไว้, archive ยังอยู่สำหรับ entry ที่ยังไม่ทำ — **รันคำสั่งเดิมซ้ำ = resume** |
| 3 | CRC / ขนาดไม่ตรง (`IntegrityError`) | `.part` ถูกลบ และ **ยังไม่ truncate archive ของ entry นั้น** |
| 4 | ปัญหา plan/state เช่น unsafe path, layout ไม่รองรับ, state ขัดแย้ง | ไม่มีไฟล์ถูกแตะก่อนเช็ก |
| 130 | กด Ctrl-C | หยุดสะอาด รันซ้ำเพื่อ resume |

### Resume / state files

ระหว่างทำงานจะมีการเขียนไฟล์ 2 ตัวข้าง archive:

- `game.zip.streamunzip-state.json` — snapshot ของ index (offset/ขนาด/CRC ของทุก entry) เขียนครั้งเดียว **ก่อนการ truncate ครั้งแรก**
- `game.zip.streamunzip-done.log` — append-only log ของ entry ที่ตรวจผ่านแล้ว (fsync ทุกบรรทัด)

ลำดับที่ปลอดภัยคือ: เขียนไฟล์ปลายทางเป็น `*.part` → fsync → ตรวจขนาด + CRC-32 → `rename` เป็นชื่อจริง → **append + fsync done log → truncate archive**

ดังนั้นถ้าไฟแนลถูกตัดกลางทาง:

- crash ก่อนบันทึก done → archive ยังมีข้อมูล entry นั้นอยู่ → รันใหม่ก็แตกซ้ำได้
- crash หลังบันทึก done แต่ก่อน truncate → ตอน resume ระบบ truncate ให้ตรง checkpoint เอง

resume ได้ต่อเมื่อใช้ `--mode` และ `-o` เดิม (หรือ `--no-resume` เพื่อเริ่มใหม่) ถ้าไฟล์ปลายทางของ entry ที่ archive ถูกคืนไปแล้วหายไป ระบบจะ **ปฏิเสธการ resume** พร้อมบอกชื่อไฟล์ ไม่พยายามเดา

---

## ทำงานยังไง

### โครงสร้าง zip ที่ทำให้เราทำแบบนี้ได้

```
[local header 1][compressed data 1][local header 2][compressed data 2] ... [central directory][EOCD]
                                                                              ▲
                                                          index อยู่ท้ายไฟล์ (ต้องมีไฟล์ครบ 64KB สุดท้าย)
```

- **Zip ไม่ได้ stream จากต้นได้** — การอ่านรายชื่อไฟล์ทั้งหมดต้องอาศัย central directory ท้ายไฟล์ (EOCD + Zip64 EOCD64) ซึ่งเป็นเหตุผลว่าทำไม `cat a.zip b.zip > c.zip` ใช้ไม่ได้ และทำไมบาง archive โหลดผ่าน pipe ไม่ได้
- แต่ **แต่ละ entry ถูกบีบอัดแยกกัน** (deflate stream ของใครของมัน) จึงแตก/เลื่อน/ตัดทีละ entry ได้ ต่างจาก solid archive อย่าง 7z solid block หรือ RAR solid ที่ต้องถอดทั้งบล็อก
- ใน central directory มี `local header offset`, `compressed size`, `uncompressed size`, `CRC-32` — พอสำหรับ random access ทีละ entry โดยไม่ใช้ `zipfile` ถือ state ค้างไว้
- entry ที่เขียนผ่าน stream (ไม่ seekable) จะมี flag bit 3 = data descriptor: ขนาดใน local header เป็น 0 แต่ **central directory มีค่าจริง** เราจึงยึดค่าจาก central directory และอ่าน local header แค่เพื่อหา `name_len/extra_len` → `data_start = hoff + 30 + name_len + extra_len`
- Zip64 = ฟิลด์ขนาด/offset 4 ไบต์ถูกตั้งเป็น `0xFFFFFFFF` แล้วเก็บค่าจริงใน extra field `0x0001` — Python `zipfile` จัดการให้ใน `infolist()` เราเก็บเป็น int ธรรมดา (test ยังไม่ครอบคลุมไฟล์ > 4 GiB — ดู Roadmap)

### โหมด `reverse` ทำงานยังไง

```
ก่อน:   [e1][e2][e3][e4][central dir]
1) แตก e4 → ตรวจ CRC → fsync → บันทึก done → truncate ที่ offset ของ e4
        [e1][e2][e3]
2) แตก e3 → ... → truncate ที่ offset ของ e3
        [e1][e2]
...
จบ:     ลบ archive (เหลือแค่ prefix ถ้าเป็น SFX) → ตรวจครบทุกไฟล์
```

ข้อดี: ไม่ต้องเขียน archive ก้อนใหม่ ไม่ต้องมีไฟล์ temp ขนาดเท่า archive — เป็นการ **ตัดปลายไฟล์ทิ้งตรง ๆ** (`os.truncate`) ซึ่งfilesystems หลัก (APFS, ext4, XFS, NTFS, exFAT) คืน block ทันที (ดูข้อจำกัดด้านล่าง)

**พื้นที่ที่ต้องว่างก่อนเริ่ม** (`estimate_extra`) คำนวณจาก index จริง:

```
keep:    extra = Σ uncompressed ของทุกไฟล์ที่เหลือ
reverse: extra = max_i( archive_on_disk_before_i + Σ extracted_before_i + U_i ) − archive_size_now
                  โดย archive_on_disk_before_i = hoff ของ entry ก่อนหน้า (หรือขนาด archive เต็มสำหรับตัวแรก)
```

ตัวอย่าง archive 20 GiB → แตกได้ 48 GiB:

| | ต้องว่างตอนเริ่ม | พื้นที่ที่ต้องมีจริงตอนจบ |
|---|---|---|
| `keep` | 48 GiB | archive 20 + ไฟล์ 48 = 68 GiB |
| `reverse` | ~28 GiB | ไฟล์ 48 GiB (archive หายไปเรื่อย ๆ) |

ข้อเสียที่ต้องรู้: `reverse` **แก้ไฟล์ archive เดิม** (ตัดปลายทิ้งทีละน้อย) ถ้าคุณยังต้องเก็บ `.zip` ไว้ให้ใช้ `--mode keep`

---

## DiskGuard: หยุดก่อนดิสก์เต็ม

1. **Reserve** — ไม่ยอมให้พื้นที่ว่างลดต่ำกว่า `--reserve` (default 512 MiB) เพราะดิสก์ที่ว่าง 0 ไบต์ทำให้ OS/swap/log พังตาม
2. **Pre-check ต่อ entry** — ก่อนเริ่มไฟล์ใหญ่ จะเช็กว่าพื้นที่พอสำหรับไฟล์นั้นทั้งไฟล์ + reserve ถ้าไม่พอจะไม่เริ่มเขียน `.part` เลย
3. **Lag compensation** — filesystem บางตัวรายงานพื้นที่ว่างช้ากว่าที่เขียนจริง (delayed allocation / dirty cache) ทุกครั้งที่เช็กจะเทียบว่า "พื้นที่ลดลงเท่ากับที่เราเขียนไหม" ส่วนที่ยังไม่สะท้อนจะถูกหักออกจากพื้นที่ที่เชื่อถือได้ (ไม่มี double-count กับ filesystem ที่อัปเดตทันที)
4. **fsync boundary** — หลัง fsync แต่ละไฟล์ จะรีเซ็ตค่าประมาณ lag เพราะข้อมูลถูก allocate ลงดิสก์จริงแล้ว

---

## ข้อจำกัดทางเทคนิค

### โครงสร้าง zip

| เรื่อง | ผลกับเครื่องมือนี้ |
|---|---|
| central directory อยู่ท้ายไฟล์ | ต้องมีไฟล์ครบก่อนเริ่ม (archive เดียว ไม่ใช่ split `.z01/.z02` — Python `zipfile` ไม่รองรับ multi-disk) |
| Zip64 (ไฟล์ > 4 GiB) | รองรับผ่าน parser ของ `zipfile`; ยังไม่มี integration test ขนาด > 4 GiB จริงใน CI (มี unit logic แต่ยังไม่ได้สร้างไฟล์ 5 GiB) |
| วิธีบีบอัด | รองรับ `stored (0)` และ `deflate (8)` — วิธีอื่น (bzip2 12, lzma 14, zstd 93) `reverse` จะปฏิเสธก่อนเริ่ม และ `keep` จะหยุดพร้อมบอกชื่อ entry |
| การเข้ารหัส | ไม่รองรับ archive ที่มี password (ตรวจ flag bit 0/6 แล้วหยุดก่อนแตะอะไร) |
| Data descriptor (bit 3) | รองรับ — ใช้ขนาดจาก central directory (มีเทสต์จาก zip ที่เขียนผ่าน non-seekable stream) |
| Entry ทับซ้อนกัน / ไม่เรียงตาม offset | `validate_layout` ตรวจและปฏิเสธ `reverse` (แนะนำ `keep`) |
| Symlink entry | ปฏิเสธทั้ง archive (กัน symlink หลุดออกนอก dest) |
| Zip-slip (`../`, absolute path, drive letter, `\`) | ปฏิเสธก่อนเขียนไฟล์ใด ๆ (`safe_parts`) |
| ชื่อซ้ำ / ชนกันแบบ case-insensitive บน macOS | ปฏิเสธ (`PathConflictError`) |
| mtime / permission bits | ยังไม่ restore (Roadmap) |
| Archive เสีย/ถูกตัด | ถ้า central directory หายจะเปิดไม่ได้; ถ้าCRC ไบต์ใน entry ผิดจะหยุดที่ entry นั้นโดย **ไม่ truncate** entry นั้น (entry อื่นก่อนหน้าที่ยืนยันแล้วยังคืนพื้นที่ไปแล้ว) |

### การคืนพื้นที่จริงบน filesystem

- **ต้องอยู่ filesystem เดียวกัน** — `st_dev` ต่างกันเมื่อไหร่ การ truncate archive ไม่ได้เพิ่มพื้นที่ว่างให้โพลเดอร์ปลายทาง (`reverse` จะ error และแนะนำ `keep`)
- **macOS APFS** — `truncate` คืน block ทันที แต่ถ้ามี **local Time Machine snapshot** (`tmutil listlocalsnapshots /`) ไบต์ที่ลบจะยังถูก snapshot ยึดไว้ พื้นที่ว่างที่เห็นใน Finder อาจไม่เพิ่มจนกว่า snapshot จะหมดอายุ/ลบ; เช่นเดียวกับ purgeable space ที่ OS อาจยังไม่คำนวณใหม่ทันที
- **ถังขยะ (Trash)** — ถ้าลาก archive ลงถังขยะบนโวลุ่มเดียวกัน ไฟล์ยังกินพื้นที่จนกว่าจะล้างถัง ขณะที่ `streamunzip` ใช้ `unlink`/`truncate` จึงคืนทันที
- **FAT32 / exFAT** — FAT32 มีเพดานไฟล์ 4 GiB (แตกไฟล์ใหญ่กว่านั้นพังไม่ว่าเครื่องมือไหน — ต้องฟอร์แมต exFAT/APFS/NTFS), exFAT คืน cluster ทันทีแต่ไม่มี CoW
- **ext4 / XFS / NTFS** — `truncate` คืน block ทันที; ไม่มี preallocate ที่ต้องยุ่ง

### Windows (.exe)

- พื้นที่ว่างอ่านผ่าน `GetDiskFreeSpaceExW` (Windows ไม่มี `os.statvfs`) — ค่า `available` คือโควตาที่ผู้ใช้ทั่วไปใช้ได้จริง
- `reverse` ใช้ `os.truncate` ตัดไฟล์ที่ยังเปิดอ่านอยู่ได้ (CRT เปิดแบบ share read/write) แต่ **การลบ archive ต้องปิด handle อ่านก่อน** — โค้ดปิดให้แล้วก่อน `unlink` (เดิมจะได้ `WinError 32 Sharing violation`)
- ReFS/NTFS/APFS/exFAT บน Windows คืน cluster เมื่อ truncate/unlink; ถ้าโฟลเดอร์ปลายทางถูก OneDrive/Defender สแกนค้าง พื้นที่อาจคืนช้าเล็กน้อย
- **long path (> 260 ตัวอักษร)**: ยังไม่เปิด `\\?\` prefix — วาง archive/ปลายทางให้พาธสั้น หรือรอ Roadmap
- คอนโซลรุ่นเก่า (code page cp437/cp1252) พิมพ์อักษรไทยไม่ได้: CLI จะแสดง `?` แทนขีด `—` บางตัว และหน้า UI ใช้เบราว์เซอร์จึงไม่มีปัญหา
- ทดสอบแล้วใต้ Wine 10 (จำลอง Windows x64): `--version`, `inspect`, `extract` (reverse + ลบ archive), `ui` server + `/api/inspect` + `/api/start` + ตรวจไฟล์ที่แตกครบ
- **SSD TRIM** — พื้นที่เชิง logical คืนทันที แต่ physical NAND จะถูกเคลียร์เมื่อ OS ส่ง TRIM (ไม่เกี่ยวกับพื้นที่ว่างที่ OS รายงาน)
- **ไฟล์ที่ยังเปิดอยู่** — การลบ/truncate ไฟล์ที่ process อื่นเปิดค้างอยู่จะคืนได้ไม่เต็มที่ (macOS: ınode ยังถูกถือจนปิด handle) — ปิดโปรแกรมที่อ่าน archive อยู่ก่อน
- **statvfs อาจตามหลัง** — เราชดเชยด้วย lag compensation ใน DiskGuard แล้ว แต่การตัดสินว่าพอ/ไม่พอขึ้นกับ kernel/filesystem driver จริง ๆ จึงควรเผื่อ `--reserve` ไว้บ้าง

---

## Rust หรือ Python?

โค้ดชุดนี้เป็น Python ล้วน (stdlib) เพราะงานหลักคือ **orchestration + นโยบายความปลอดภัย** ซึ่ง Python เขียนสั้นและตรวจสอบง่าย ส่วน hot loop (zlib inflate + อ่าน/เขียน) จริง ๆ วิ่งใน C อยู่แล้ว (`zlib` module) ตัวเลขจริงในเครื่องทดสอบ: แตก 215 MiB (มีไฟล์ zero 120 MiB) ได้ ~740 MiB/s, 240 MiB random ได้ ~350–1800 MiB/s (ขึ้นกับ cache)

| ส่วนงาน | Python (ตอนนี้) | Rust (ถ้าจะทำต่อ) | เหตุผล |
|---|---|---|---|
| CLI, parser, progress | ✅ เหมาะ | ✅ | Python เร็วกว่าในการดูแล; Rust ได้ single binary |
| DiskGuard / state machine / resume | ✅ เหมาะ | ⚠️ เขียนซ้ำยาวกว่า | logic เยอะ, ต้องเทสต์บ่อย — Python ได้เปรียบ |
| อ่าน/ถอด deflate ต่อ chunk | ✅ เร็วพอ (zlib C) | ✅ เร็วกว่า ~1.3–2x, memory ต่ำกว่า | Python `zlib.decompressobj` เป็น C อยู่แล้ว; Rust ใช้ `flate2`/`miniz_oxide` |
| Parallel decompress หลาย entry | ❌ ติด GIL (ใช้ multiprocessing ได้แต่ overhead) | ✅ rayon ง่าย | ถ้าต้องการความเร็วสูงสุดบน archive หลายพันไฟล์เล็ก |
| Single static binary แจกจ่าย | ❌ ต้องมี Python 3.9+ | ✅ | แจกให้คนอื่นใช้ |
| Zip64 / method อื่น (zstd, lzma) | ⚠️ ทำได้แต่ต้องต่อ lib | ✅ crate ecosystem | `zip` crate รองรับครบกว่า |

**ข้อเสนอ**: ใช้ Python เป็นตัวหลักไปก่อน (repo นี้) แล้วค่อยย้าย "แกนอ่าน-ถอด-เขียน" เป็น Rust ถ้าต้องการ:
1. binary เดียวไม่ต้องพึ่ง Python
2. แตก archive หลายหมื่นไฟล์เล็ก ๆ เร็วขึ้น (parallel)
3. รองรับ zstd/lzma/zip64 ครบ

โครงที่เหมาะถ้าทำ Rust: crate `streamunzip-core` (lib) + `streamunzip` (CLI) โดย reuse แนวคิดจาก repo นี้ตรง ๆ — เก็บ index เป็น struct, `Entry` มี `hoff/data_start/csize/usize/crc/method`, ใช้ `flate2::read::DeflateDecoder` ครอบ `Take<File>` ต่อ chunk, `File::set_len(hoff)` แทน `truncate`, และ state เป็น JSON เดียวกัน. Crate ที่ควรดูเป็นแนวทาง: [`zip-rs/zip2`](https://github.com/zip-rs/zip2) (zip parser ใน Rust), [`ouch-org/ouch`](https://github.com/ouch-org/ouch) (CLI จัดการ compression หลาย format) — หมายเหตุ: ยังไม่ได้คอมไพล์โค้ด Rust ใน repo นี้ (เครื่องที่พัฒนาไม่มี Rust toolchain) จึงไม่ใส่โค้ด Rust ที่ยังไม่ผ่านการรันลงใน production path

---

## แนวคิดที่ยืมมาจากโปรเจกต์อื่น

- **CPython `Lib/zipfile.py`** — การอ่าน EOCD/Zip64 และ central directory, การตรวจ CRC-32 ตอนอ่านจบ, กฎ data descriptor (bit 3), การแปลงชื่อ cp437/UTF-8
- **Info-ZIP / `unzip`** — การตรวจ path traversal (zip-slip) และการแยก directory entry ด้วย `/`
- **Rust `zip` crate (`zip-rs/zip2`)** — โครงสร้าง `ZipArchive` แบบ index-in-memory + stream ต่อ entry
- **`ouch`** — UX การเลือก format/คำเตือนก่อนทับไฟล์ (ของเราตัดมาเฉพาะแนวคิดแจ้งเตือน/ยืนยันด้วย `--dry-run` และ `inspect`)
- แนวคิด **"truncate from the tail"** สำหรับ archive ที่มี directory ท้ายไฟล์ เป็นเทคนิคเดียวกับการอ่าน zip แบบ reverse ที่ใช้ในเครื่องมือกู้ไฟล์บางประเภท — จุดที่ repo นี้เพิ่มคือทำเป็นขั้นตอนที่ตรวจ CRC + fsync + state ก่อนทุกครั้งที่ตัด

---

## โครงสร้างโปรเจกต์

```
streamunzip/
├── pyproject.toml
├── README.md
├── LICENSE
├── docs/
│   ├── PLAN.md              # แผนพัฒนา/roadmap
│   └── screenshots/         # ภาพหน้าจอ UI
├── packaging/
│   ├── entry.py             # entry point สำหรับ PyInstaller
│   └── build.py             # build one-file exe/binary (cross-platform)
├── .github/workflows/
│   ├── tests.yml
│   └── build-exe.yml        # Windows + macOS artifacts
├── src/streamunzip/
│   ├── __main__.py          # python -m streamunzip
│   ├── cli.py               # argparse: ui / extract / inspect, exit codes, parse_size
│   ├── core.py              # Job planning, state store, 2 modes, events, inspect, render
│   ├── diskguard.py         # DiskGuard: reserve + lag compensation + fsync boundary
│   ├── zipindex.py          # Entry/Index, central+local header parsing, layout/path safety
│   ├── progress.py          # zero-dependency progress line (tty/non-tty) + on_event hook
│   ├── webui.py             # HTTP server + job manager + SSE (stdlib only)
│   └── web/                 # index.html · style.css · app.js (vanilla, no build step)
└── tests/
    ├── test_streamunzip.py  # 18 tests: roundtrip, low-disk abort+resume, zip-slip, CRC, CLI
    └── test_webui.py        # 18 tests: HTTP API, SSE replay, file browser, host/CSRF guards
```

การไหลของข้อมูล:

```
build_index(archive) ──► entries: [Entry(name, hoff, data_start, csize, usize, crc, method)]
        │
plan_targets(dest) ──► ตรวจ unsafe path/ชื่อซ้ำ ──► targets[name]
        │
validate_layout() ──► reverse ทำได้ไหม (ไม่ทับซ้อน + อยู่ใน central directory)
        │
estimate_extra(mode) ──► DiskGuard.require(extra)
        │
state snapshot (fsync) ──► loop:
        │                    dir  → mkdir
        │                    file → _iter_decoded(src, entry, chunk) → tmp.part
        │                           → crc32 + count → guard.account
        │                           → fsync → ตรวจ size/CRC → rename
        │                           → append done (fsync) → [reverse] os.truncate(archive, hoff)
        └─► reverse/delete-source: unlink(archive) → ลบ state
```

## เทสต์ที่ครอบคลุม

- roundtrip ทั้ง `keep` และ `reverse` (deflate, stored, ไฟล์ zero ขนาดใหญ่, ไฟล์ว่าง, empty dir, nested dirs)
- data descriptor entry (zip ที่เขียนผ่าน non-seekable stream)
- พื้นที่ตึง: `reverse` ทำได้ในพื้นที่ที่ `keep` ทำไม่ได้, peak usage ไม่แตะ reserve
- จำลองดิสก์เต็มกลางไฟล์: `.part` ถูกลบ, done log ตรงกับไฟล์จริง, resume ต่อได้ทั้งสองโหมด
- pre-check ต่อ entry: ไม่เริ่มไฟล์ใหญ่ถ้าพื้นที่ไม่พอ
- `--delete-source` ลบ archive หลังตรวจครบเท่านั้น
- zip-slip (`../`, absolute, drive letter, `\`), ชื่อซ้ำ, archive ถูกตัด, CRC ผิด (archive ไม่ถูก truncate)
- ปฏิเสธ resume ถ้าไฟล์ปลายทางของ entry ที่คืนพื้นที่แล้วหายไป
- `inspect` / `plan` / `--dry-run` ไม่เขียนไฟล์, CLI ผ่าน subprocess
- Web UI: เสิร์ฟ static asset พร้อม CSP, ตรวจ `Host`/`X-StreamUnzip` header (กัน DNS rebinding/CSRF), `/api/fs` file browser, `/api/inspect` plans + verdicts, run จริงผ่าน HTTP + อ่าน SSE จนจบ, replay event ซ้ำได้, job ไม่พบ = 404, cancel ก่อนเริ่มไม่แตะ archive, cancel กลาง entry แล้ว `.part` ถูกลบ + resume ได้

## Roadmap

- [ ] Rust core (flate2) สำหรับ hot loop + parallel decompress (feature flag / crate แยก)
- [ ] คืน mtime + permission bits (และ safe subset ของ exec bit)
- [ ] รองรับ bzip2 / lzma / zstd (`keep` ก่อน แล้วค่อย `reverse`)
- [ ] Integration test Zip64 จริง (> 4 GiB) ใน CI
- [ ] ตัวเลือก `--exclude/--include` และ `--only` บางโฟลเดอร์
- [ ] รายงานสรุปเป็น JSON (`--json`) สำหรับ scripting
- [ ] Windows long-path tests
- [x] Web UI (`streamunzip ui`) + one-file `.exe` / binary build (PyInstaller; `packaging/build.py`)
- [x] Windows support: `GetDiskFreeSpaceExW`, ปิด handle ก่อนลบ archive, console encoding fallback (ทดสอบใต้ Wine 10)
- [ ] GitHub Actions build artifacts — workflow พร้อมที่ `.github/workflows/build-exe.yml` แต่ต้อง push ด้วย token ที่มี `workflow` scope

## License

MIT — ดู [LICENSE](LICENSE)
