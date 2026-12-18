"""Lokalny samopodpisany certyfikat TLS (auto-HTTPS dla mikrofonu i PWA w domowym Wi-Fi)."""
from __future__ import annotations

import datetime as _dt
import ipaddress
import json
import logging
import socket
from pathlib import Path
from typing import Optional

from .config import Settings, home_dir

log = logging.getLogger("hub.tls")


def detect_lan_ipv4() -> str:
    """Wykrywa podstawowy lokalny adres IPv4 komputera w sieci Wi-Fi/LAN."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except Exception:
        pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            return ip
    except Exception:
        pass
    return "127.0.0.1"


def ensure_tls_cert(
    cert_dir: Optional[Path] = None,
    extra_ips: Optional[list[str]] = None,
    extra_dns: Optional[list[str]] = None,
) -> tuple[Path, Path]:
    """Tworzy lub zwraca lokalny samopodpisany certyfikat TLS (cert.pem, key.pem) dla HTTPS w Wi-Fi."""
    tls_dir = cert_dir or (home_dir() / "data" / "tls")
    tls_dir.mkdir(parents=True, exist_ok=True)
    cert_path = tls_dir / "cert.pem"
    key_path = tls_dir / "key.pem"
    meta_path = tls_dir / "san_meta.json"

    ips: set[str] = {"127.0.0.1", detect_lan_ipv4()}
    dns_names: set[str] = {"localhost"}
    try:
        host = socket.gethostname().strip()
        if host:
            dns_names.add(host)
            if "." not in host:
                dns_names.add(f"{host}.local")
    except Exception:
        pass
    for ip in extra_ips or []:
        if ip:
            ips.add(ip.strip())
    for d in extra_dns or []:
        if d:
            dns_names.add(d.strip())

    desired_meta = {"ips": sorted(ips), "dns": sorted(dns_names)}
    if cert_path.exists() and key_path.exists() and meta_path.exists():
        try:
            cur_meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if cur_meta == desired_meta:
                from cryptography import x509

                existing = x509.load_pem_x509_certificate(cert_path.read_bytes())
                exp = getattr(existing, "not_valid_after_utc", None)
                if exp is None:
                    exp = existing.not_valid_after.replace(tzinfo=_dt.timezone.utc)
                if exp > _dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(days=30):
                    return cert_path, key_path
        except Exception:
            pass

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([
        x509.NameAttribute(NameOID.COUNTRY_NAME, "PL"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "ai-game-hub Local"),
        x509.NameAttribute(NameOID.COMMON_NAME, "ai-game-hub Wi-Fi"),
    ])

    san_entries: list[x509.GeneralName] = [x509.DNSName(d) for d in sorted(dns_names)]
    for ip_str in sorted(ips):
        try:
            san_entries.append(x509.IPAddress(ipaddress.ip_address(ip_str)))
        except ValueError:
            pass

    now = _dt.datetime.now(_dt.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - _dt.timedelta(days=1))
        .not_valid_after(now + _dt.timedelta(days=825))
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )

    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    meta_path.write_text(json.dumps(desired_meta, ensure_ascii=False, indent=2), encoding="utf-8")
    log.info("Wygenerowano lokalny certyfikat TLS dla IP: %s", ", ".join(sorted(ips)))
    return cert_path, key_path


def phone_base_url(settings: Settings, phones_active: bool) -> Optional[str]:
    """Adres Huba dla telefonu w Wi-Fi (IP wykrywane przy każdym wywołaniu) albo None, gdy telefony nie mają dostępu."""
    srv = settings.server
    if phones_active:
        ip = detect_lan_ipv4()
        return None if ip.startswith("127.") else f"https://{ip}:{srv.phone_port}"
    if srv.host in ("127.0.0.1", "localhost", "::1"):
        return None
    ip = detect_lan_ipv4() if srv.host in ("0.0.0.0", "", "::") else srv.host
    if not ip or ip.startswith("127."):
        return None
    return f"{'https' if srv.tls else 'http'}://{ip}:{srv.port}"


def resolve_tls_files(settings: Settings) -> Optional[tuple[Path, Path]]:
    """Zwraca (cert_path, key_path) gdy włączono server.tls, albo None dla zwykłego HTTP."""
    srv = settings.server
    if not srv.tls:
        return None
    if srv.tls_certfile and srv.tls_keyfile:
        cp, kp = Path(srv.tls_certfile), Path(srv.tls_keyfile)
        if not cp.is_absolute():
            cp = home_dir() / cp
        if not kp.is_absolute():
            kp = home_dir() / kp
        return cp, kp
    return ensure_tls_cert()
