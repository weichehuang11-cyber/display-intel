"""外網判斷（Tailscale Funnel 與 Cloudflare Tunnel）與 Cloudflare Access JWT 驗證。只用標準函式庫。

原則（Grok 目標單 12-25 §7.4）：
- 標頭只能讓規則「變嚴」，不能讓規則「變鬆」。帶 Cloudflare 標頭（CF-Connecting-IP、Cf-Ray、Cf-Access-Jwt-Assertion）
  的請求一律當外網（就算沒設 WEB_EXTERNAL_PROXY），外網規則照舊：密碼 16 字以上、登入 7 天、不能送到 GitHub。
- 來源 IP 只有在 WEB_EXTERNAL_PROXY=cloudflare 時才讀 CF-Connecting-IP，不然任何人都能假造 IP 躲開鎖定。
- WEB_CLOUDFLARED_PEERS（cloudflared 容器的 IP 或網段，逗號分開）：從這些位址來的請求，就算標頭被拿掉也當外網。
- 有設 WEB_CF_ACCESS_TEAM（例如 myteam.cloudflareaccess.com）和 WEB_CF_ACCESS_AUD 時，外網（Cloudflare）請求
  必須帶有效的 Access JWT（RS256、aud、iss、exp），否則 403。抓不到金鑰時一律擋（寧可打不開也不放行）。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import re
import threading
import time
import urllib.request

log = logging.getLogger(__name__)

CF_HEADERS = ("CF-Connecting-IP", "Cf-Ray", "Cf-Access-Jwt-Assertion")
TEAM_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}\.cloudflareaccess\.com$")
CERTS_TTL = 3600
_SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")  # DigestInfo（PKCS#1 v1.5）


def _peers(env: dict) -> list:
    out = []
    for p in (env.get("WEB_CLOUDFLARED_PEERS") or "").split(","):
        p = p.strip()
        if not p:
            continue
        try:
            out.append(ipaddress.ip_network(p, strict=False))
        except ValueError:
            log.warning("WEB_CLOUDFLARED_PEERS 有看不懂的值：%r（略過）", p)
    return out


def _in(peer: str, nets: list) -> bool:
    try:
        ip = ipaddress.ip_address(peer)
    except ValueError:
        return False
    return any(ip in n for n in nets)


def external_kind(headers, peer: str, env: dict) -> str:
    """回傳 ""（家裡網路）、"funnel"、"cloudflare"。"""
    if any((headers.get(h) or "").strip() for h in CF_HEADERS):
        return "cloudflare"
    if (env.get("WEB_EXTERNAL_PROXY") or "").strip().lower() == "cloudflare" and _in(peer, _peers(env)):
        return "cloudflare"
    if (headers.get("Tailscale-Funnel-Request") or "").strip():
        return "funnel"
    return ""


def client_ip(headers, peer: str, env: dict, kind: str) -> str:
    """登入鎖定用的來源 IP。Cloudflare 模式才信 CF-Connecting-IP（而且要是合法 IP）。"""
    if kind == "cloudflare" and (env.get("WEB_EXTERNAL_PROXY") or "").strip().lower() == "cloudflare":
        v = (headers.get("CF-Connecting-IP") or "").strip()
        try:
            return str(ipaddress.ip_address(v))
        except ValueError:
            pass
    xff = [x.strip() for x in (headers.get("X-Forwarded-For") or "").split(",") if x.strip()]
    return xff[-1] if xff else peer


# ---------------------------------------------------------------- Access JWT

def _b64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _b64int(s: str) -> int:
    return int.from_bytes(_b64(s), "big")


def rs256_ok(signing_input: bytes, sig: bytes, n: int, e: int) -> bool:
    """RSASSA-PKCS1-v1_5 + SHA-256 驗章（RFC 8017 §8.2.2）。"""
    k = (n.bit_length() + 7) // 8
    if len(sig) != k or k < 128:  # 至少 1024 位元
        return False
    s = int.from_bytes(sig, "big")
    if s >= n:
        return False
    em = pow(s, e, n).to_bytes(k, "big")
    t = _SHA256_PREFIX + hashlib.sha256(signing_input).digest()
    if k < len(t) + 11:
        return False
    expected = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    return hmac.compare_digest(em, expected)


class AccessVerifier:
    def __init__(self, team: str, aud: str, fetch=None):
        self.team, self.aud = (team or "").strip().lower(), (aud or "").strip()
        self.enabled = bool(self.team and self.aud)
        if self.enabled and not TEAM_RE.match(self.team):
            log.error("WEB_CF_ACCESS_TEAM 要是「名稱.cloudflareaccess.com」：%r；外網（Cloudflare）請求會全部擋下", self.team)
        self._fetch = fetch or self._fetch_certs
        self._keys: dict = {}
        self._at = 0.0
        self.lock = threading.Lock()

    def _fetch_certs(self) -> dict:
        url = f"https://{self.team}/cdn-cgi/access/certs"
        with urllib.request.urlopen(url, timeout=5) as r:  # noqa: S310（網址固定在 cloudflareaccess.com）
            return json.loads(r.read(200_000))

    def keys(self, force: bool = False) -> dict:
        with self.lock:
            if force or not self._keys or time.time() - self._at > CERTS_TTL:
                try:
                    data = self._fetch()
                    keys = {k["kid"]: (_b64int(k["n"]), _b64int(k["e"])) for k in data.get("keys", [])
                            if k.get("kty") == "RSA" and k.get("kid") and k.get("n") and k.get("e")}
                    if keys:
                        self._keys, self._at = keys, time.time()
                except Exception as exc:  # 網路、格式錯誤都算抓不到
                    log.warning("抓不到 Cloudflare Access 金鑰：%s", exc)
            return self._keys

    def check(self, token: str, now: float | None = None) -> tuple[bool, str]:
        if not self.enabled:
            return True, ""
        if not TEAM_RE.match(self.team):
            return False, "WEB_CF_ACCESS_TEAM 設定不對"
        try:
            h64, p64, s64 = (token or "").split(".")
            head, claims, sig = json.loads(_b64(h64)), json.loads(_b64(p64)), _b64(s64)
        except (ValueError, TypeError):
            return False, "沒有 Cloudflare Access 憑證"
        if head.get("alg") != "RS256":
            return False, "憑證格式不對"
        key = self.keys().get(head.get("kid")) or self.keys(force=True).get(head.get("kid"))
        if not key or not rs256_ok(f"{h64}.{p64}".encode(), sig, *key):
            return False, "憑證簽章不對"
        now = time.time() if now is None else now
        aud = claims.get("aud")
        auds = aud if isinstance(aud, list) else [aud]
        if self.aud not in auds:
            return False, "憑證不是給這個網站的"
        if claims.get("iss") != f"https://{self.team}":
            return False, "憑證發行者不對"
        if not isinstance(claims.get("exp"), (int, float)) or claims["exp"] < now:
            return False, "憑證過期了，請重新通過 Cloudflare Access"
        if isinstance(claims.get("nbf"), (int, float)) and claims["nbf"] > now + 60:
            return False, "憑證還沒生效"
        return True, ""


def token_from(headers) -> str:
    t = (headers.get("Cf-Access-Jwt-Assertion") or "").strip()
    if t:
        return t
    for part in (headers.get("Cookie") or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == "CF_Authorization":
            return v.strip()
    return ""
