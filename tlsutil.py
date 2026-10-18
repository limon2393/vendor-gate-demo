"""Self-signed HTTPS certificate for Vendor Gate (created once in data/tls)."""
import ipaddress
import os
import socket
from datetime import datetime, timedelta, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

import db

TLS_DIR = os.path.join(db.DATA_DIR, "tls")
CERT = os.path.join(TLS_DIR, "cert.pem")
KEY = os.path.join(TLS_DIR, "key.pem")
CER = os.path.join(TLS_DIR, "VendorGate.cer")   # same certificate, DER, for double-click install on Windows


def _names(extra):
    host = socket.gethostname()
    dns, ips = {host, host.lower(), "localhost"}, {"127.0.0.1"}
    try:
        fqdn = socket.getfqdn()
        if fqdn:
            dns.add(fqdn)
        for ip in socket.gethostbyname_ex(host)[2]:
            ips.add(ip)
    except OSError:
        pass
    for item in [x.strip() for x in (extra or "").split(",") if x.strip()]:
        try:
            ipaddress.ip_address(item)
            ips.add(item)
        except ValueError:
            dns.add(item)
    return host, sorted(dns), sorted(ips)


def ensure_cert(extra_hosts=""):
    """Create the certificate if missing. Returns (cert_path, key_path, created?)."""
    if os.path.exists(CERT) and os.path.exists(KEY):
        return CERT, KEY, False
    os.makedirs(TLS_DIR, exist_ok=True)
    host, dns, ips = _names(extra_hosts)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"Vendor Gate ({host})"),
                      x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Vendor Gate")])
    now = datetime.now(timezone.utc)
    san = [x509.DNSName(d) for d in dns] + [x509.IPAddress(ipaddress.ip_address(i)) for i in ips]
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=5 * 365))
            .add_extension(x509.SubjectAlternativeName(san), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, key_encipherment=True, key_cert_sign=True,
                                         content_commitment=False, data_encipherment=False, key_agreement=False,
                                         crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(key, hashes.SHA256()))
    with open(KEY, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                  serialization.NoEncryption()))
    with open(CERT, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(CER, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.DER))
    return CERT, KEY, True


def cert_names():
    try:
        cert = x509.load_pem_x509_certificate(open(CERT, "rb").read())
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        return [str(n.value) for n in san], cert.not_valid_after_utc.strftime("%Y-%m-%d")
    except Exception:
        return [], ""
