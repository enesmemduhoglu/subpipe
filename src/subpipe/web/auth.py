"""Kimlik: Cloudflare Access.

Uygulama yalnızca 127.0.0.1'e bağlanıyor; dışarıdan gelen her istek
cloudflared üzerinden geliyor ve Cloudflare her zaman `Cf-Connecting-Ip`
başlığını ekliyor. Ayrım buna dayanıyor:

- Cloudflare başlığı YOK  → bu makinenin kendisi (geliştirme) → "local"
- Cloudflare başlığı VAR → Access JWT'si zorunlu, e-posta oradan okunur.

`Cf-Access-Authenticated-User-Email` başlığına tek başına güvenilmiyor:
Access yanlış yapılandırılırsa istemci onu kendisi gönderebilir. İmzalı JWT
(`Cf-Access-Jwt-Assertion`) Access'in takım anahtarlarıyla doğrulanıyor.
"""

from __future__ import annotations

from functools import lru_cache

from fastapi import HTTPException, Request

from .settings import Settings

LOCAL_USER = "local"
_LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}


@lru_cache(maxsize=4)
def _jwks_client(team_domain: str):
    import jwt

    return jwt.PyJWKClient(f"https://{team_domain}/cdn-cgi/access/certs")


def _verify(token: str, settings: Settings) -> str:
    import jwt

    try:
        key = _jwks_client(settings.cf_team_domain).get_signing_key_from_jwt(token).key
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            audience=settings.cf_aud,
            issuer=f"https://{settings.cf_team_domain}",
        )
    except Exception as exc:  # imza, süre, aud, ağ — hepsi aynı sonuç
        raise HTTPException(401, f"Cloudflare Access doğrulaması başarısız: {exc}") from exc
    email = str(claims.get("email") or "").strip().lower()
    if not email:
        raise HTTPException(401, "Access token'ında e-posta yok")
    return email


def current_user(request: Request, settings: Settings) -> str:
    via_cloudflare = "cf-connecting-ip" in request.headers or "cf-ray" in request.headers
    if not via_cloudflare:
        host = request.client.host if request.client else ""
        if host in _LOCAL_HOSTS:
            return LOCAL_USER
        raise HTTPException(403, "Yalnızca Cloudflare Tunnel üzerinden erişilebilir")

    if not (settings.cf_team_domain and settings.cf_aud):
        raise HTTPException(
            503,
            "Cloudflare Access yapılandırılmamış: .env'e CF_ACCESS_TEAM_DOMAIN ve "
            "CF_ACCESS_AUD yazılmadan tünel üzerinden erişim kapalı.",
        )
    token = request.headers.get("cf-access-jwt-assertion") or request.cookies.get("CF_Authorization")
    if not token:
        raise HTTPException(401, "Cloudflare Access oturumu yok")
    return _verify(token, settings)
