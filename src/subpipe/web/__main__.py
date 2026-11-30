"""`python -m subpipe.web` — sunucuyu başlat.

Proje kökünden çalıştırılmalı: config.local.yaml, .env, work/ ve
assets/fonts/ göreli yollarla okunuyor (scripts/serve.ps1 bunu yapıyor).
"""

from __future__ import annotations

import sys

from dotenv import find_dotenv, load_dotenv

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


def main() -> None:
    load_dotenv(find_dotenv(usecwd=True))

    import uvicorn

    from .app import create_app
    from .settings import Settings

    settings = Settings()
    print(f"subpipe web: http://{settings.host}:{settings.port}  (işler: {settings.jobs_dir})")
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port,
                log_level="info", proxy_headers=False)


if __name__ == "__main__":
    main()
