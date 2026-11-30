"""Web arayüzünü başlatır: boş bir port bulur, tarayıcıyı açar, sunucuyu çalıştırır.

    python run_web.py            # 8080'den başlayıp ilk boş portu kullanır
    python run_web.py 9000       # belirli bir porttan başla
"""

from __future__ import annotations

import socket
import sys
import threading
import webbrowser

import uvicorn


def _free_port(start: int = 8080, tries: int = 50) -> int:
    for port in range(start, start + tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise SystemExit("Boş port bulunamadı (8080-8130 arası dolu).")


def main() -> None:
    start = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
    port = _free_port(start)
    url = f"http://127.0.0.1:{port}"
    print(f"\n  Arayüz:  {url}\n  Kapatmak için bu pencereyi kapatın.\n", flush=True)
    threading.Timer(2.0, lambda: webbrowser.open(url)).start()
    uvicorn.run("app:app", host="127.0.0.1", port=port, log_level="info")


if __name__ == "__main__":
    main()
