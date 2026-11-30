"""Video -> Türkçe altyazı ve/veya Türkçe dublaj işleme hattı.

Adımlar:
  1. Videoyu edin (yt-dlp ile linkten indir ya da yüklenen dosyayı kullan)
  2. Sesi çıkar (ffmpeg, 16 kHz mono wav)
  3. Konuşmayı yazıya dök (faster-whisper, yerel/CPU)
  4. Metni Türkçeye çevir (argostranslate, çevrimdışı; gerekirse İngilizce pivot)
  5. İstenen çıktıya göre:
       - altyazı: .srt üretilir ve videoya gömülür (hardsub)
       - dublaj:  her segment Piper TTS ile Türkçe seslendirilir, zamana
                  sığdırılır, tek ses parçası olur ve orijinal sesin yerine geçer
  6. ffmpeg ile son video üretilir

`output_mode`: "sub" (yalnız altyazı) | "dub" (yalnız dublaj) | "sub+dub" (ikisi)

İşler bellekte tutulur; her iş kendi thread'inde çalışır ve ilerlemesini _JOBS'a yazar.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import traceback
from pathlib import Path

# --- ASCII olmayan yol düzeltmesi -----------------------------------------------
# Windows'ta bu makinenin kullanıcı adı ASCII olmayan karakterler içerebiliyor
# (ör. "İloş"). Hem `sentencepiece` (argostranslate) hem de `piper.exe`, ASCII
# olmayan yollardaki model dosyalarını açamıyor / çöküyor. Bu yüzden model ve
# çalışma verilerini ASCII bir klasöre yönlendiriyoruz. argostranslate import
# EDİLMEDEN önce ayarlanmalı.
_ASCII_DATA = os.environ.get("ALTYAZI_DATA_DIR", r"C:\Users\Public\altyazi-ceviri")
if not _ASCII_DATA.isascii():
    _ASCII_DATA = r"C:\Users\Public\altyazi-ceviri"
os.environ.setdefault("ARGOS_CHUNK_TYPE", "MINISBD")
os.environ.setdefault("ARGOS_STANZA_AVAILABLE", "false")
os.environ.setdefault("ARGOS_PACKAGES_DIR", os.path.join(_ASCII_DATA, "argos-packages"))
os.environ.setdefault("XDG_DATA_HOME", os.path.join(_ASCII_DATA, "share"))
os.environ.setdefault("XDG_CACHE_HOME", os.path.join(_ASCII_DATA, "cache"))
os.environ.setdefault("STANZA_RESOURCES_DIR", os.path.join(_ASCII_DATA, "stanza"))
for _d in ("argos-packages", "share", "cache", "stanza", "piper-rt"):
    os.makedirs(os.path.join(_ASCII_DATA, _d), exist_ok=True)


def _ensure_ffmpeg_on_path() -> None:
    """ffmpeg PATH'te değilse winget kurulum klasörünü PATH'e ekle."""
    from shutil import which
    if which("ffmpeg") and which("ffprobe"):
        return
    roots = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages",
        Path(os.environ.get("ProgramFiles", "")),
        Path(r"C:\ffmpeg"),
    ]
    for root in roots:
        if not root.is_dir():
            continue
        for exe in root.glob("**/ffmpeg.exe"):
            os.environ["PATH"] = str(exe.parent) + os.pathsep + os.environ.get("PATH", "")
            return


_ensure_ffmpeg_on_path()
# -----------------------------------------------------------------------------

_JOBS: dict[str, dict] = {}
_LOCK = threading.Lock()
_MODELS: dict[str, object] = {}
_PIPER_RT: tuple[Path, Path] | None = None


# --------------------------------------------------------------------------- API

def start_job(job_id: str, workdir: str | Path, source_type: str,
              source_value: str, opts: dict) -> None:
    with _LOCK:
        _JOBS[job_id] = {
            "id": job_id,
            "status": "queued",       # queued | running | done | error
            "stage": "Sıraya alındı",
            "progress": 0,
            "mode": (opts.get("output_mode") or "sub"),
            "source_lang": None,
            "translated": None,
            "error": None,
            "output_path": None,
        }
    threading.Thread(
        target=_run,
        args=(job_id, Path(workdir), source_type, source_value, opts),
        daemon=True,
    ).start()


def get_job(job_id: str) -> dict | None:
    with _LOCK:
        job = _JOBS.get(job_id)
        return dict(job) if job else None


def _update(job_id: str, **kw) -> None:
    with _LOCK:
        if job_id in _JOBS:
            _JOBS[job_id].update(kw)


# ----------------------------------------------------------------------- pipeline

def _run(job_id, workdir: Path, source_type, source_value, opts):
    try:
        mode = (opts.get("output_mode") or "sub").strip()
        need_dub = "dub" in mode
        need_subs = "sub" in mode or not need_dub

        _update(job_id, status="running", stage="Video hazırlanıyor", progress=2)
        video = _acquire_video(job_id, workdir, source_type, source_value)

        _update(job_id, stage="Ses çıkarılıyor", progress=10)
        wav = workdir / "audio.wav"
        _extract_audio(video, wav)

        _update(job_id, stage="Konuşma yazıya dökülüyor (Whisper)", progress=15)
        segments, detected_lang = _transcribe(job_id, wav, opts)
        _update(job_id, source_lang=detected_lang)

        forced = (opts.get("source_lang") or "auto").strip()
        lang = forced if forced and forced != "auto" else detected_lang

        if lang == "tr":
            _update(job_id, stage="Kaynak zaten Türkçe, çeviri atlanıyor",
                    translated=False, progress=64)
            tr_segments = [s for s in segments if s[2].strip()]
        else:
            _update(job_id, stage="Türkçeye çevriliyor", translated=True, progress=63)
            tr_segments = _translate(job_id, segments, lang or "en")

        srt_name = None
        if need_subs:
            srt_path = workdir / "subs.srt"
            _write_srt(tr_segments, srt_path)
            srt_name = srt_path.name

        dub_wav = None
        if need_dub:
            _update(job_id, stage="Türkçe seslendirme üretiliyor (Piper)", progress=72)
            dub_wav = _dub(job_id, tr_segments, video, workdir)

        _update(job_id, stage="Video hazırlanıyor (ffmpeg)",
                progress=88 if need_dub else 80)
        out = workdir / "output.mp4"
        _mux(job_id, video, srt_name, dub_wav, out, workdir, burn_subs=need_subs)

        _update(job_id, status="done", stage="Tamamlandı", progress=100,
                output_path=str(out))
    except Exception as e:  # noqa: BLE001 - hata mesajını kullanıcıya iletiyoruz
        _update(job_id, status="error", stage="Hata",
                error=f"{type(e).__name__}: {e}")
        traceback.print_exc()
    finally:
        shutil.rmtree(Path(_ASCII_DATA) / "piper-rt" / f"job_{job_id}",
                      ignore_errors=True)


# ------------------------------------------------------------------------- adımlar

def _acquire_video(job_id, workdir: Path, source_type, source_value) -> Path:
    if source_type == "file":
        return Path(source_value)

    import yt_dlp

    def hook(d):
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done = d.get("downloaded_bytes") or 0
            if total:
                _update(job_id, stage="Video indiriliyor",
                        progress=2 + int(done / total * 7))

    ydl_opts = {
        "outtmpl": str(workdir / "input.%(ext)s"),
        "format": "bv*+ba/b",
        "merge_output_format": "mp4",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "progress_hooks": [hook],
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        ydl.download([source_value])

    cands = sorted(workdir.glob("input.*"))
    vids = [p for p in cands
            if p.suffix.lower() in (".mp4", ".mkv", ".webm", ".mov", ".m4v")]
    vids = vids or cands
    if not vids:
        raise RuntimeError("Video indirilemedi (yt-dlp çıktısı yok).")
    return vids[0]


def _extract_audio(video: Path, wav: Path) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000",
         str(wav)],
        check=True, capture_output=True,
    )


def _get_model(size: str):
    if size not in _MODELS:
        from faster_whisper import WhisperModel
        _MODELS[size] = WhisperModel(size, device="cpu", compute_type="int8")
    return _MODELS[size]


def _transcribe(job_id, wav: Path, opts: dict):
    size = opts.get("model_size") or "small"
    model = _get_model(size)

    kwargs = dict(vad_filter=True, beam_size=1)
    forced = (opts.get("source_lang") or "auto").strip()
    if forced and forced != "auto":
        kwargs["language"] = forced

    seg_iter, info = model.transcribe(str(wav), **kwargs)
    total = info.duration or 0
    segments: list[list] = []
    for seg in seg_iter:
        text = (seg.text or "").strip()
        if text:
            segments.append([seg.start, seg.end, text])
        if total:
            _update(job_id, progress=15 + min(46, int(seg.end / total * 46)))
    return segments, info.language


_sp_patched = False


def _patch_sentencepiece_unicode_paths() -> None:
    """`sentencepiece` Windows'ta ASCII olmayan yol içeren model dosyalarını
    açamıyor (ör. kullanıcı adı "İloş"). Modeli bytes olarak okuyup
    `model_proto` ile yükleyerek bu sınırı aşarız."""
    global _sp_patched
    if _sp_patched:
        return
    try:
        import sentencepiece as spm
        from argostranslate import tokenizer as _tok

        def lazy_processor(self):
            if self.processor is None:
                with open(self.model_file, "rb") as fh:
                    self.processor = spm.SentencePieceProcessor(model_proto=fh.read())
            return self.processor

        _tok.SentencePieceTokenizer.lazy_processor = lazy_processor
    except Exception:  # noqa: BLE001 - yama başarısızsa eski davranışa düş
        pass
    _sp_patched = True


def _ensure_argos(from_code: str, to_code: str = "tr") -> None:
    """Gereken çeviri paketlerini (varsa doğrudan, yoksa İngilizce pivot) kurar."""
    _patch_sentencepiece_unicode_paths()
    import argostranslate.package as pkg

    installed = {(p.from_code, p.to_code) for p in pkg.get_installed_packages()}
    has_pivot = (from_code, "en") in installed and ("en", to_code) in installed
    if (from_code, to_code) in installed or has_pivot:
        return

    pkg.update_package_index()
    avail = pkg.get_available_packages()

    def install(a: str, b: str) -> None:
        if (a, b) in installed:
            return
        match = next((p for p in avail if p.from_code == a and p.to_code == b), None)
        if match is None:
            raise RuntimeError(f"'{a} -> {b}' için çeviri paketi bulunamadı.")
        pkg.install_from_path(match.download())

    if any(p.from_code == from_code and p.to_code == to_code for p in avail):
        install(from_code, to_code)
        return

    if from_code != "en":
        install(from_code, "en")
    install("en", to_code)


def _translate(job_id, segments: list[list], from_code: str) -> list[list]:
    from argostranslate import translate as atr

    if not from_code or from_code == "auto":
        from_code = "en"
    _ensure_argos(from_code, "tr")

    # İlk segmenti korumasız çevir: motor hiç çalışmıyorsa (eksik paket, bozuk
    # model, yol sorunu) işi sessizce bitirmek yerine açıkça hata ver.
    if segments:
        probe = atr.translate(segments[0][2], from_code, "tr")
        if not (probe or "").strip():
            raise RuntimeError("Çeviri motoru boş sonuç döndürdü.")

    n = len(segments) or 1
    out: list[list] = []
    for i, (start, end, text) in enumerate(segments):
        tr = ""
        for _ in range(2):
            try:
                tr = (atr.translate(text, from_code, "tr") or "").strip()
            except Exception:  # noqa: BLE001
                tr = ""
            if tr:
                break
        # Çeviri boşsa satırı hiç ekleme: altyazıda/dublajda asla kaynak dil
        # (İngilizce) metni gösterilmez.
        if tr:
            out.append([start, end, tr])
        _update(job_id, progress=63 + int((i + 1) / n * 8))
    return out


def _fmt_ts(sec: float) -> str:
    ms = int(round(max(sec, 0.0) * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _write_srt(segments: list[list], path: Path) -> None:
    lines: list[str] = []
    idx = 0
    for start, end, text in segments:
        if not text.strip():
            continue
        if end <= start:
            end = start + 1.2
        idx += 1
        lines += [str(idx), f"{_fmt_ts(start)} --> {_fmt_ts(end)}", text, ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def _probe_duration(media: Path) -> float:
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(media)],
            capture_output=True, text=True, check=True,
        )
        return float(r.stdout.strip())
    except Exception:  # noqa: BLE001
        return 0.0


# ----------------------------------------------------------------- Türkçe dublaj

def _find_piper() -> tuple[Path, Path]:
    """piper.exe ve Türkçe ses (.onnx) dosyasını bulur."""
    here = Path(__file__).parent
    exe_cands = [
        Path(os.environ.get("PIPER_EXE", "")),
        here.parent / "piper" / "piper.exe",             # taşınabilir paket
        here / "_piper" / "bin" / "piper" / "piper.exe",  # geliştirme
        Path(shutil.which("piper") or ""),
    ]
    exe = next((p for p in exe_cands if p and p.is_file()), None)
    if exe is None:
        raise RuntimeError(
            "Piper TTS bulunamadı (Türkçe dublaj için gerekli). "
            "piper.exe'yi 'piper' klasörüne koyun ya da PIPER_EXE ayarlayın."
        )
    voice_env = Path(os.environ.get("PIPER_VOICE", ""))
    if voice_env.is_file():
        return exe, voice_env
    search = [exe.parent, exe.parent.parent, here / "_piper", here.parent / "piper",
              here.parent / "models"]
    for d in search:
        if d.is_dir():
            hits = sorted(d.glob("tr_TR-*.onnx")) or sorted(d.glob("*.onnx"))
            if hits:
                return exe, hits[0]
    raise RuntimeError("Türkçe Piper ses modeli (tr_TR-*.onnx) bulunamadı.")


def _piper_runtime() -> tuple[Path, Path]:
    """Piper'ı ASCII bir yola kopyalar (Unicode yolda piper.exe çöküyor).
    (piper.exe, ses.onnx) döner."""
    global _PIPER_RT
    if _PIPER_RT and _PIPER_RT[0].is_file() and _PIPER_RT[1].is_file():
        return _PIPER_RT

    exe, voice = _find_piper()
    rt = Path(_ASCII_DATA) / "piper-rt"
    rt.mkdir(parents=True, exist_ok=True)

    if not (rt / "piper.exe").is_file():
        for item in exe.parent.iterdir():
            dst = rt / item.name
            if item.is_dir():
                shutil.copytree(item, dst, dirs_exist_ok=True)
            else:
                shutil.copy2(item, dst)

    vdst = rt / voice.name
    if not vdst.is_file():
        shutil.copy2(voice, vdst)
        vjson = Path(str(voice) + ".json")
        if vjson.is_file():
            shutil.copy2(vjson, Path(str(vdst) + ".json"))

    _PIPER_RT = (rt / "piper.exe", vdst)
    return _PIPER_RT


def _voice_sample_rate(voice: Path) -> int:
    try:
        cfg = json.loads(Path(str(voice) + ".json").read_text(encoding="utf-8"))
        return int(cfg.get("audio", {}).get("sample_rate", 22050))
    except Exception:  # noqa: BLE001
        return 22050


def _run_ff(cmd: list[str]) -> None:
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0:
        raise RuntimeError("ffmpeg: " + r.stderr.decode("utf-8", "replace")[-400:])


def _atempo_chain(ratio: float) -> str:
    """atempo tek filtrede 0.5–2.0 destekler; daha hızlı için zincirler."""
    ratio = max(1.0, min(ratio, 3.0))
    if ratio <= 2.0:
        return f"atempo={ratio:.4f}"
    return f"atempo=2.0,atempo={ratio / 2.0:.4f}"


def _piper_say(exe: Path, voice: Path, text: str, out_wav: Path) -> None:
    subprocess.run(
        [str(exe), "--model", str(voice), "--output_file", str(out_wav)],
        input=(text.strip() + "\n").encode("utf-8"),
        cwd=str(exe.parent), capture_output=True, check=True,
    )


def _dub(job_id, segments: list[list], video: Path, workdir: Path) -> Path:
    """Türkçe segmentleri seslendirip zaman çizelgesine oturtur, tek wav döner."""
    exe, voice = _piper_runtime()
    sr = _voice_sample_rate(voice)
    total = _probe_duration(video)
    if total <= 0 and segments:
        total = segments[-1][1] + 2.0
    total = max(total, 1.0)

    scratch = Path(_ASCII_DATA) / "piper-rt" / f"job_{job_id}"
    shutil.rmtree(scratch, ignore_errors=True)
    scratch.mkdir(parents=True, exist_ok=True)

    def silence(path: Path, dur: float) -> Path:
        _run_ff(["ffmpeg", "-y", "-f", "lavfi", "-t", f"{max(dur, 0.01):.3f}",
                 "-i", f"anullsrc=r={sr}:cl=mono",
                 "-c:a", "pcm_s16le", str(path)])
        return path

    parts: list[Path] = []
    if not segments:
        return silence(scratch / "all.wav", total)

    if segments[0][0] > 0.05:
        parts.append(silence(scratch / "lead.wav", segments[0][0]))

    n = len(segments)
    for i, (start, end, text) in enumerate(segments):
        nxt = segments[i + 1][0] if i + 1 < n else total
        span = max(nxt - start, 0.25)
        part = scratch / f"p{i:04d}.wav"
        try:
            raw = scratch / f"s{i:04d}.wav"
            _piper_say(exe, voice, text, raw)
            d = _probe_duration(raw)
            af = []
            if d > span * 1.02 and d > 0:
                af.append(_atempo_chain(d / span))
            af.append("apad")
            _run_ff(["ffmpeg", "-y", "-i", str(raw), "-af", ",".join(af),
                     "-t", f"{span:.3f}", "-ar", str(sr), "-ac", "1",
                     "-c:a", "pcm_s16le", str(part)])
        except Exception:  # noqa: BLE001 - bir segment seslendirilemezse sessizlik koy
            silence(part, span)
        parts.append(part)
        _update(job_id, progress=72 + int((i + 1) / n * 14))

    listfile = scratch / "list.txt"
    listfile.write_text("".join(f"file '{p.as_posix()}'\n" for p in parts),
                        encoding="utf-8")
    dub = scratch / "dub.wav"
    _run_ff(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(listfile),
             "-t", f"{total:.3f}", "-ar", str(sr), "-ac", "1",
             "-c:a", "pcm_s16le", str(dub)])
    return dub


# ------------------------------------------------------------------- son birleştirme

def _mux(job_id, video: Path, srt_name: str | None, dub_wav: Path | None,
         out: Path, workdir: Path, burn_subs: bool) -> None:
    """Altyazıyı gömer ve/veya sesi Türkçe dublajla değiştirir.

    subtitles filtresine göreli dosya adı veriyoruz ve ffmpeg'i workdir içinde
    çalıştırıyoruz; böylece Windows yol/kaçış sorunlarından kaçınıyoruz.
    """
    dur = _probe_duration(video)
    base = 88 if dub_wav is not None else 80

    cmd = ["ffmpeg", "-y", "-i", str(video)]
    if dub_wav is not None:
        cmd += ["-i", str(dub_wav)]

    if burn_subs and srt_name:
        style = ("FontName=Arial,FontSize=18,PrimaryColour=&H00FFFFFF,"
                 "OutlineColour=&H90000000,BorderStyle=3,Outline=1,Shadow=0,MarginV=28")
        cmd += ["-vf", f"subtitles={srt_name}:force_style='{style}'",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "23"]
    else:
        cmd += ["-c:v", "copy"]

    if dub_wav is not None:
        cmd += ["-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-b:a", "192k",
                "-shortest"]
    else:
        cmd += ["-map", "0:v:0", "-map", "0:a:0?", "-c:a", "aac", "-b:a", "160k"]

    cmd += ["-progress", "pipe:1", "-nostats", "-loglevel", "error", out.name]

    proc = subprocess.Popen(
        cmd, cwd=str(workdir),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    assert proc.stdout is not None
    for line in proc.stdout:
        line = line.strip()
        if line.startswith("out_time_ms=") and dur:
            try:
                cur = int(line.split("=", 1)[1]) / 1_000_000
                _update(job_id, progress=base + min(99 - base,
                                                    int(cur / dur * (99 - base))))
            except ValueError:
                pass
    proc.wait()
    if proc.returncode != 0:
        err = proc.stderr.read() if proc.stderr else ""
        raise RuntimeError(f"ffmpeg birleştirme hatası: {err[:500]}")
