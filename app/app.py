"""Türkçe Altyazı Çevirici - FastAPI sunucusu.

Çalıştırma:
    python -m uvicorn app:app --host 127.0.0.1 --port 8000
Ardından tarayıcıdan http://127.0.0.1:8000 adresini aç.
"""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse

import pipeline

BASE = Path(__file__).parent
DATA = BASE / "data" / "jobs"
DATA.mkdir(parents=True, exist_ok=True)

MAX_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024  # 2 GB

app = FastAPI(title="Türkçe Altyazı Çevirici")


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return (BASE / "static" / "index.html").read_text(encoding="utf-8")


@app.post("/api/jobs")
async def create_job(
    url: str = Form(""),
    model_size: str = Form("small"),
    source_lang: str = Form("auto"),
    output_mode: str = Form("sub"),  # sub | dub | sub+dub
    file: UploadFile | None = File(None),
):
    url = (url or "").strip()
    has_file = file is not None and bool(file.filename)
    if not url and not has_file:
        raise HTTPException(400, "Bir video linki girin ya da dosya yükleyin.")

    job_id = uuid.uuid4().hex[:12]
    workdir = DATA / job_id
    workdir.mkdir(parents=True, exist_ok=True)

    if has_file:
        dest = workdir / ("upload_" + Path(file.filename).name)
        size = 0
        with dest.open("wb") as f:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    f.close()
                    shutil.rmtree(workdir, ignore_errors=True)
                    raise HTTPException(413, "Dosya çok büyük (üst sınır 2 GB).")
                f.write(chunk)
        source_type, source_value = "file", str(dest)
    else:
        source_type, source_value = "url", url

    if output_mode not in ("sub", "dub", "sub+dub"):
        output_mode = "sub"

    pipeline.start_job(
        job_id, workdir, source_type, source_value,
        {"model_size": model_size, "source_lang": source_lang,
         "output_mode": output_mode},
    )
    return {"id": job_id}


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str):
    job = pipeline.get_job(job_id)
    if not job:
        raise HTTPException(404, "İş bulunamadı.")
    return job


@app.get("/api/jobs/{job_id}/download")
def job_download(job_id: str):
    job = pipeline.get_job(job_id)
    if not job or job.get("status") != "done" or not job.get("output_path"):
        raise HTTPException(404, "Çıktı henüz hazır değil.")
    return FileResponse(
        job["output_path"],
        media_type="video/mp4",
        filename="turkce-altyazili.mp4",
    )
