import os
import uuid
import json
import shutil
import subprocess
from pathlib import Path
from datetime import datetime
from urllib.parse import quote
from PIL import Image
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse

app = FastAPI(title="LightShare + LightVideo MVP")

RAW_DIR = Path("/data/raw")
COMP_DIR = Path("/data/compressed")
DB_FILE = Path("/data/db.json")
USERS_FILE = Path("/data/users.json")
TPL_DIR = Path("/app/templates")
BASE_URL = os.getenv("BASE_URL", "http://localhost:8000")

RAW_DIR.mkdir(parents=True, exist_ok=True)
COMP_DIR.mkdir(parents=True, exist_ok=True)
if not DB_FILE.exists():
    DB_FILE.write_text("{}")
if not USERS_FILE.exists():
    USERS_FILE.write_text("{}")

TIERS = {
    "free":       {"name": "Free",       "uploads": 10,     "max_file_mb": 15,  "max_vid_mb": 50,   "custom_links": 0},
    "student":    {"name": "Student",    "uploads": 100,    "max_file_mb": 50,  "max_vid_mb": 100,  "custom_links": 0},
    "ultimate":   {"name": "Ultimate",   "uploads": 1000,   "max_file_mb": 150, "max_vid_mb": 500,  "custom_links": 1},
    "enterprise": {"name": "Enterprise", "uploads": 999999, "max_file_mb": 500, "max_vid_mb": 2000, "custom_links": 3},
}


def load_json(path: Path) -> dict:
    return json.loads(path.read_text())


def save_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2))


def human_size(num_bytes: int) -> str:
    val = float(num_bytes)
    for unit in ["B", "KB", "MB", "GB"]:
        if val < 1024.0:
            return f"{val:.1f} {unit}"
        val /= 1024.0
    return f"{val:.1f} TB"


def get_user(request: Request):
    uid = request.cookies.get("ls_uid") or uuid.uuid4().hex[:12]
    users = load_json(USERS_FILE)
    month_key = datetime.utcnow().strftime("%Y-%m")
    if uid not in users or users[uid].get("month") != month_key:
        tier = users.get(uid, {}).get("tier", "free")
        bonus = users.get(uid, {}).get("bonus_uploads", 0)
        users[uid] = {"tier": tier, "month": month_key, "used": 0, "bonus_uploads": bonus}
        save_json(USERS_FILE, users)
    return uid, users[uid]


def compress_pdf(src: Path, dst: Path) -> None:
    mrc_cmd = [
        "ocrmypdf", "--skip-text", "--optimize", "3",
        "--jpeg-quality", "35", "--png-quality", "35",
        "--fast-web-view", "1", str(src), str(dst)
    ]
    res = subprocess.run(mrc_cmd, capture_output=True, text=True)
    if res.returncode != 0 or not dst.exists() or dst.stat().st_size >= src.stat().st_size:
        gs_cmd = [
            "gs", "-sDEVICE=pdfwrite", "-dCompatibilityLevel=1.4",
            "-dPDFSETTINGS=/ebook", "-dNOPAUSE", "-dQUIET", "-dBATCH",
            f"-sOutputFile={dst}", str(src)
        ]
        subprocess.run(gs_cmd, check=True)


def compress_image(src: Path, dst: Path) -> None:
    with Image.open(src) as img:
        img = img.convert("RGB")
        img.thumbnail((720, 720))
        img.save(dst, format="WEBP", quality=28, method=4)


def compress_video(src: Path, dst: Path) -> None:
    cmd = [
        "ffmpeg", "-y", "-i", str(src),
        "-vf", "scale='min(640,iw)':-2,fps=24",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "30",
        "-c:a", "aac", "-b:a", "48k", "-ac", "1",
        "-movflags", "+faststart", str(dst)
    ]
    subprocess.run(cmd, check=True)


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    uid, u = get_user(request)
    t = TIERS[u["tier"]]
    limit = t["uploads"] + u.get("bonus_uploads", 0)
    rem = max(0, limit - u["used"])
    custom_display = "block" if t["custom_links"] > 0 else "none"

    page = (TPL_DIR / "index.html").read_text()
    replacements = {
        "@TIER_NAME@": t["name"],
        "@REM@": str(rem),
        "@LIMIT@": str(limit),
        "@CUSTOM_DISPLAY@": custom_display,
        "@MAX_FILE@": str(t["max_file_mb"]),
        "@MAX_VID@": str(t["max_vid_mb"]),
    }
    for k, v in replacements.items():
        page = page.replace(k, v)

    resp = HTMLResponse(page)
    resp.set_cookie("ls_uid", uid, max_age=365 * 86400)
    return resp


@app.post("/api/upload")
async def api_upload(request: Request, file: UploadFile = File(...), custom_slug: str = Form("")):
    uid, u = get_user(request)
    t = TIERS[u["tier"]]
    limit = t["uploads"] + u.get("bonus_uploads", 0)
    if u["used"] >= limit:
        raise HTTPException(402, "Monthly upload limit reached! Upgrade or unlock +10 uploads.")

    ext = Path(file.filename).suffix.lower()
    is_vid = ext in [".mp4", ".mov", ".mkv", ".avi", ".webm"]
    max_bytes = (t["max_vid_mb"] if is_vid else t["max_file_mb"]) * 1024 * 1024

    db = load_json(DB_FILE)
    clean_custom = "".join(c for c in custom_slug.lower() if c.isalnum() or c == "-")[:24]
    if clean_custom and t["custom_links"] > 0 and clean_custom not in db:
        slug = clean_custom
    else:
        slug = uuid.uuid4().hex[:7]

    raw_path = RAW_DIR / f"{slug}{ext}"
    with raw_path.open("wb") as buffer:
        shutil.copyfileobj(file.file, buffer)

    orig_size = raw_path.stat().st_size
    if orig_size > max_bytes:
        raw_path.unlink(missing_ok=True)
        raise HTTPException(413, f"File exceeds your {t['name']} tier limit ({max_bytes // (1024 * 1024)} MB).")

    try:
        if ext == ".pdf":
            out_name, kind = f"{slug}.pdf", "pdf"
            compress_pdf(raw_path, COMP_DIR / out_name)
        elif ext in [".jpg", ".jpeg", ".png", ".webp"]:
            out_name, kind = f"{slug}.webp", "image"
            compress_image(raw_path, COMP_DIR / out_name)
        elif is_vid:
            out_name, kind = f"{slug}.mp4", "video"
            compress_video(raw_path, COMP_DIR / out_name)
        else:
            raise HTTPException(400, "Unsupported file type.")
    finally:
        raw_path.unlink(missing_ok=True)

    comp_size = (COMP_DIR / out_name).stat().st_size
    saved_pct = max(0, int((1 - (comp_size / max(orig_size, 1))) * 100))

    db[slug] = {
        "title": file.filename,
        "file": out_name,
        "kind": kind,
        "orig_size": orig_size,
        "comp_size": comp_size,
        "saved_pct": saved_pct,
    }
    save_json(DB_FILE, db)

    users = load_json(USERS_FILE)
    users[uid]["used"] += 1
    save_json(USERS_FILE, users)

    return JSONResponse({"redirect": f"/s/{slug}", "saved_pct": saved_pct})


@app.post("/api/video-link")
def api_video_link(request: Request, url: str = Form(...)):
    uid, u = get_user(request)
    t = TIERS[u["tier"]]
    if u["used"] >= t["uploads"] + u.get("bonus_uploads", 0):
        raise HTTPException(402, "Monthly limit reached! Upgrade or unlock +10 uploads.")

    slug = uuid.uuid4().hex[:7]
    out_name = f"{slug}.mp4"
    out_path = COMP_DIR / out_name

    cmd = [
        "yt-dlp",
        "-f", "best[height<=360][ext=mp4]/worst[ext=mp4]/best[height<=360]",
        "--no-playlist", "--max-filesize", f"{t['max_vid_mb']}M",
        "-o", str(out_path), url,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0 or not out_path.exists():
        raise HTTPException(400, f"Could not extract video: {res.stderr[:180]}")

    comp_size = out_path.stat().st_size
    db = load_json(DB_FILE)
    db[slug] = {
        "title": "Ultra-Lite Web Video (360p)",
        "file": out_name,
        "kind": "video",
        "orig_size": int(comp_size * 5.5),
        "comp_size": comp_size,
        "saved_pct": 82,
    }
    save_json(DB_FILE, db)

    users = load_json(USERS_FILE)
    users[uid]["used"] += 1
    save_json(USERS_FILE, users)

    return JSONResponse({"redirect": f"/s/{slug}", "saved_pct": 82})


@app.get("/s/{slug}", response_class=HTMLResponse)
def share_page(slug: str):
    db = load_json(DB_FILE)
    item = db.get(slug)
    if not item:
        raise HTTPException(404, "Link expired or not found")

    share_url = f"{BASE_URL}/s/{slug}"
    dl_url = f"{BASE_URL}/raw/{item['file']}"
    orig_h = human_size(item["orig_size"])
    comp_h = human_size(item["comp_size"])
    saved_h = human_size(max(0, item["orig_size"] - item["comp_size"]))
    bar_width = max(5, 100 - item["saved_pct"])
    wa_msg = quote(f"{item['title']} ({comp_h} instead of {orig_h} - Saved {item['saved_pct']}% data!) {share_url}")

    page = (TPL_DIR / "share.html").read_text()
    replacements = {
        "@SAVED_PCT@": str(item["saved_pct"]),
        "@SAVED_H@": saved_h,
        "@ORIG_H@": orig_h,
        "@COMP_H@": comp_h,
        "@BAR_WIDTH@": str(bar_width),
        "@TITLE@": item["title"],
        "@VID_DISPLAY@": "block" if item["kind"] == "video" else "none",
        "@IMG_DISPLAY@": "block" if item["kind"] == "image" else "none",
        "@DL_URL@": dl_url,
        "@WA_MSG@": wa_msg,
        "@SHARE_URL@": share_url,
        "@BASE_URL@": BASE_URL,
    }
    for k, v in replacements.items():
        page = page.replace(k, v)

    return HTMLResponse(page)


@app.get("/raw/{filename}")
def serve_file(filename: str):
    path = COMP_DIR / filename
    if not path.exists():
        raise HTTPException(404, "File not found")
    return FileResponse(path)

