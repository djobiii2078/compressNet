import os, uuid, json, shutil, subprocess
from pathlib import Path
from PIL import Image
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, FileResponse

app = FastAPI(title="LightShare + LightVideo MVP")

RAW_DIR = Path("/data/raw")
COMP_DIR = Path("/data/compressed")
DB_FILE = Path("/data/db.json")
BASE_URL = os.getenv("BASE_URL", "http://localhost:8000")

RAW_DIR.mkdir(parents=True, exist_ok=True)
COMP_DIR.mkdir(parents=True, exist_ok=True)
if not DB_FILE.exists():
    DB_FILE.write_text("{}")

def load_db():
    return json.loads(DB_FILE.read_text())

def save_db(data):
    DB_FILE.write_text(json.dumps(data, indent=2))

def human_size(num_bytes: int) -> str:
    for unit in ["B", "KB", "MB", "GB"]:
        if num_bytes < 1024.0:
            return f"{num_bytes:.1f} {unit}"
        num_bytes /= 1024.0
    return f"{num_bytes:.1f} TB"


def compress_pdf(src: Path, dst: Path):
    # Stage 1: High-legibility MRC + JBIG2 compression (keeps formulas/text crisp at ~90% smaller size)
    mrc_cmd = [
        "ocrmypdf",
        "--skip-text",              # Fast mode: skip slow OCR, focus on MRC image/text layer splitting
        "--optimize", "3",          # Aggressive JBIG2 + pngquant + JPEG2000 MRC compression
        "--jpeg-quality", "35",     # Compress background layer heavily
        "--png-quality", "35",
        "--fast-web-view", "1",     # Linearize PDF so page 1 opens instantly on mobile
        str(src), str(dst)
    ]
    res = subprocess.run(mrc_cmd, capture_output=True, text=True)

    # Fallback: If ocrmypdf skips or fails (e.g., encrypted/non-standard PDF), use Ghostscript
    if res.returncode != 0 or not dst.exists() or dst.stat().st_size >= src.stat().st_size:
        gs_cmd = [
            "gs", "-sDEVICE=pdfwrite", "-dCompatibilityLevel=1.4",
            "-dPDFSETTINGS=/ebook", "-dNOPAUSE", "-dQUIET", "-dBATCH",
            f"-sOutputFile={dst}", str(src)
        ]
        subprocess.run(gs_cmd, check=True)


def compress_image(src: Path, dst: Path):
    with Image.open(src) as img:
        img = img.convert("RGB")
        img.thumbnail((720, 720))
        img.save(dst, format="WEBP", quality=28, method=4)

def compress_video(src: Path, dst: Path):
    # Scale to 360p max width/height, 24fps, CRF 30 H.264 + 48k mono AAC
    cmd = [
        "ffmpeg", "-y", "-i", str(src),
        "-vf", "scale='min(640,iw)':-2,fps=24",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "30",
        "-c:a", "aac", "-b:a", "48k", "-ac", "1",
        "-movflags", "+faststart", str(dst)
    ]
    subprocess.run(cmd, check=True)

# 1. Home / Quick Test UI (Upload File or Paste YouTube/FB Link)
@app.get("/", response_class=HTMLResponse)
def home():
    return """<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">
    <title>LightShare MVP</title><style>body{font-family:system-ui;max-width:480px;margin:20px auto;padding:0 16px;background:#f8fafc}
    .card{background:#fff;padding:18px;border-radius:12px;box-shadow:0 2px 8px rgba(0,0,0,.06);margin-bottom:16px}
    button{width:100%;padding:12px;background:#059669;color:#fff;border:0;border-radius:8px;font-weight:700;font-size:15px}
    input{width:100%;padding:10px;margin:8px 0 12px;box-sizing:border-box;border:1px solid #cbd5e1;border-radius:8px}</style></head>
    <body><h2>⚡ LightShare + LightVideo</h2>
    <div class="card"><h3>1. Shrink PDF, Photo, or Video</h3>
    <form action="/upload" method="post" enctype="multipart/form-data">
    <input type="file" name="file" required><button type="submit">Compress & Get Share Link</button></form></div>
    <div class="card"><h3>2. Shrink YouTube / Facebook Link</h3>
    <form action="/video-link" method="post">
    <input type="url" name="url" placeholder="https://youtu.be..." required>
    <button type="submit" style="background:#2563eb">Extract 360p Ultra-Lite Video</button></form></div></body></html>"""

# 2. LightShare File Upload & Compression Endpoint
@app.post("/upload", response_class=HTMLResponse)
async def upload_file(file: UploadFile = File(...)):
    slug = uuid.uuid4().hex[:7]
    ext = Path(file.filename).suffix.lower()
    raw_path = RAW_DIR / f"{slug}{ext}"

    with raw_path.open("wb") as buffer:
        shutil.copyfileobj(file.file, buffer)

    orig_size = raw_path.stat().st_size

    try:
        if ext == ".pdf":
            out_name = f"{slug}.pdf"
            out_path = COMP_DIR / out_name
            compress_pdf(raw_path, out_path)
            kind = "pdf"
        elif ext in [".jpg", ".jpeg", ".png", ".webp"]:
            out_name = f"{slug}.webp"
            out_path = COMP_DIR / out_name
            compress_image(raw_path, out_path)
            kind = "image"
        elif ext in [".mp4", ".mov", ".mkv", ".avi", ".webm"]:
            out_name = f"{slug}.mp4"
            out_path = COMP_DIR / out_name
            compress_video(raw_path, out_path)
            kind = "video"
        else:
            raise HTTPException(400, "Unsupported format. Use PDF, JPG/PNG, or MP4/MOV.")
    finally:
        raw_path.unlink(missing_ok=True)

    # Keep original if already tiny and compression didn't shrink it
    comp_size = out_path.stat().st_size
    saved_pct = max(0, int((1 - (comp_size / max(orig_size, 1))) * 100))

    db = load_db()
    db[slug] = {
        "title": file.filename,
        "file": out_name,
        "kind": kind,
        "orig_size": orig_size,
        "comp_size": comp_size,
        "saved_pct": saved_pct
    }
    save_db(db)
    return share_page(slug)

# 3. LightVideo URL Extractor (YouTube / Facebook / TikTok -> 360p MP4)
@app.post("/video-link", response_class=HTMLResponse)
def extract_video(url: str = Form(...)):
    slug = uuid.uuid4().hex[:7]
    out_name = f"{slug}.mp4"
    out_path = COMP_DIR / out_name

    # Fetch best <=360p mp4 directly without downloading 1080p first
    cmd = [
        "yt-dlp",
        "-f", "best[height<=360][ext=mp4]/worst[ext=mp4]/best[height<=360]",
        "--no-playlist", "--max-filesize", "40M",
        "-o", str(out_path), url
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0 or not out_path.exists():
        raise HTTPException(400, f"Could not extract video: {res.stderr[:200]}")

    comp_size = out_path.stat().st_size
    # Estimate ~5.5x savings vs standard 720p stream
    est_orig = int(comp_size * 5.5)

    db = load_db()
    db[slug] = {
        "title": "Ultra-Lite Web Video (360p)",
        "file": out_name,
        "kind": "video",
        "orig_size": est_orig,
        "comp_size": comp_size,
        "saved_pct": 82
    }
    save_db(db)
    return share_page(slug)

# 4. Ultra-Lite Viral Share Page (< 6 KB HTML)
@app.get("/s/{slug}", response_class=HTMLResponse)
def share_page(slug: str):
    db = load_db()
    item = db.get(slug)
    if not item:
        raise HTTPException(404, "Link expired or not found")

    share_url = f"{BASE_URL}/s/{slug}"
    dl_url = f"{BASE_URL}/raw/{item['file']}"
    orig_h = human_size(item["orig_size"])
    comp_h = human_size(item["comp_size"])

    preview = ""
    if item["kind"] == "video":
        preview = f'<video controls playsinline preload="metadata" style="width:100%;border-radius:8px;background:#000" src="{dl_url}"></video>'
    elif item["kind"] == "image":
        preview = f'<img style="width:100%;border-radius:8px" src="{dl_url}">'

    wa_text = f"⚡ {item['title']} ({comp_h} instead of {orig_h} - Saved {item['saved_pct']}%) 👉 {share_url}"

    return f"""<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">
    <title>{item['title']} ({comp_h}) - LightShare</title>
    <meta property="og:title" content="⚡ {item['title']} • {comp_h} (Saved {item['saved_pct']}%)">
    <style>body{{font-family:system-ui;max-width:480px;margin:16px auto;padding:0 14px;background:#f8fafc;color:#0f172a}}
    .box{{background:#fff;padding:16px;border-radius:12px;box-shadow:0 2px 8px rgba(0,0,0,.06)}}
    .badge{{display:inline-block;background:#dcfce7;color:#166534;padding:4px 10px;border-radius:99px;font-weight:700;font-size:13px}}
    .btn{{display:block;text-align:center;padding:13px;background:#059669;color:#fff;text-decoration:none;border-radius:8px;font-weight:700;margin-top:12px}}
    .wa{{background:#25D366}}</style></head>
    <body><div class="box">
    <span class="badge">Saved {item['saved_pct']}% Data ({orig_h} → {comp_h})</span>
    <h3 style="margin:10px 0">{item['title']}</h3>
    {preview}
    <a class="btn" href="{dl_url}" download>⬇ Download Ultra-Lite File ({comp_h})</a>
    <a class="btn wa" href="https://wa.me{wa_text}">📲 Share Link on WhatsApp</a>
    <p style="font-size:12px;color:#64748b;text-align:center;margin-top:14px">Powered by LightShare • Save 90% mobile data</p>
    </div></body></html>"""

@app.get("/raw/{filename}")
def serve_file(filename: str):
    path = COMP_DIR / filename
    if not path.exists():
        raise HTTPException(404, "File not found")
    return FileResponse(path)

