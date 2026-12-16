# แผนพัฒนา streamunzip

## เป้าหมาย
เครื่องมือแตก `.zip` ขนาดใหญ่บนดิสก์จำกัด ที่ (1) ไม่โหลดทั้ง archive เข้าหน่วยความจำ,
(2) ไม่ทำให้ดิสก์เต็มค้าง, (3) คืนพื้นที่ archive ระหว่างทางได้อย่างปลอดภัย,
(4) หยุด/resume ได้โดยไม่ทำไฟล์เสีย

## เฟส 0 — v0.1.0 (repo นี้)
- [x] `zipindex`: snapshot index จาก central directory + local header, ตรวจ layout, zip-slip, ชื่อชนกัน
- [x] `diskguard`: reserve + lag compensation + fsync boundary
- [x] `core`: โหมด `reverse` (truncate ทีละ entry หลัง fsync+CRC), `keep`, `--delete-source`
- [x] state: index snapshot + append-only done log (fsync ก่อน truncate ทุกครั้ง)
- [x] resume ได้ทั้งสองโหมด; ปฏิเสธถ้า state/ไฟล์ปลายทางขัดแย้ง
- [x] `inspect` + `extract --dry-run` + progress + exit codes
- [x] เทสต์ 18 รายการ (unittest, stdlib ล้วน)

## เฟส 0.5 — v0.2.0 (UI + exe)
- [x] `streamunzip ui`: HTTP server (stdlib) + job manager + SSE + file browser + CSP/Host guard
- [x] หน้าเว็บ obsidian-glass (index.html/style.css/app.js, ไม่มี build step, ไม่มี dependency)
- [x] `core.extract_archive(on_event=..., cancel=...)` + `ExtractionCancelled` + `Summary.reclaimed`
- [x] inspect จาก state snapshot ได้ระหว่าง reverse ถูกตัด archive ไปแล้ว
- [x] `packaging/build.py` (PyInstaller one-file; `--noupx` จำเป็นตอน build ใต้ Wine), `--exe` Windows ทดสอบใต้ Wine 10
- [x] Windows: `GetDiskFreeSpaceExW`, ปิด handle ก่อน `unlink`
- [x] เทสต์รวม 36 รายการ (18 engine + 18 web API/SSE)
- [ ] push `.github/workflows/build-exe.yml` (ต้องมี `workflow` scope) เพื่อให้ CI แนบ artifact

## เฟส 0.6 — v0.3.0 (โฟกัสเกม: สถานะงานชัดเจน)
- [x] หัวข้อสถานะในหน้า run: “กำลังเตรียมแตกไฟล์เกม / กำลังแตกไฟล์เกม / กำลังตรวจสอบและปิดงาน / แตกไฟล์เกมเสร็จแล้ว / หยุดไว้กลางทาง”
- [x] บรรทัดรองบอกตำแหน่งไฟล์ที่กำลังเขียน (`กำลังเขียนไฟล์เกมที่ N จาก M ลงดิสก์`) + ชื่อไฟล์และขนาดใต้หลอด
- [x] ข้อความ dock/ปุ่มเริ่มงาน/สถานะ chip ปรับให้เป็นภาษา “แตกไฟล์เกม”
- [x] `document.title` แสดง % และสถานะ (เห็นในแท็บ/ทาสก์บาร์)
- [x] คงขอบเขต: ตัวโปรแกรมมีหน้าที่แค่แตกไฟล์ — ผู้ใช้เปิดโฟลเดอร์แล้วรันเกม `.exe` เอง (ไม่มีปุ่ม launch)
- [x] เทสต์ 37 รายการผ่าน (เพิ่มเทสต์ตรวจข้อความสถานะใน asset) + ตรวจ UI ด้วย headless Chromium + build exe/mac ใหม่

## เฟส 1 — ความทนทาน
- [ ] ทดสอบ Zip64 จริง (> 4 GiB ต่อไฟล์/offset) และ archive ที่มี comment ท้ายไฟล์
- [ ] restore mtime + permission bits
- [ ] `--include` / `--exclude` และ `--only <dir>`
- [ ] `--json` summary
- [ ] Windows path/long-path tests + CI matrix (ubuntu/macos/windows, py3.9–3.13)

## เฟส 2 — สมรรถนะ
- [ ] Rust core crate (`streamunzip-core`) สำหรับ decode/verify loop, เรียกจาก CLI หรือใช้เป็น standalone binary
- [ ] parallel decompress หลาย entry (โดยเฉพาะ archive ที่มีไฟล์เล็กจำนวนมาก)
- [ ] รองรับ bzip2 / lzma / zstd (เริ่มที่ `keep`)

## เฟส 3 — ส่วนเสริม
- [ ] `streamunzip verify` (ตรวจ CRC ทั้ง archive โดยไม่เขียนไฟล์)
- [ ] `streamunzip repack` (ลดขนาด archive โดยไม่ต้องแตก — เก็บเฉพาะ entry ที่เลือก)
- [ ] TUI / progress หลายไฟล์พร้อมกัน
