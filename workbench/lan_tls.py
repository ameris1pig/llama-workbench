import hashlib
import ipaddress
import socket
import ssl
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer


def configure(directory, address):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    directory.mkdir(parents=True, exist_ok=True)
    certfile = directory / f"workbench-{address}.cer"
    keyfile = directory / f"workbench-{address}.key"
    now = datetime.now(timezone.utc)
    if not certfile.exists() or not keyfile.exists() or (
            x509.load_pem_x509_certificate(certfile.read_bytes()).not_valid_after_utc < now + timedelta(days=1)):
        key = ec.generate_private_key(ec.SECP256R1())
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, address)])
        addresses = {address, "127.0.0.1"}
        names = [x509.IPAddress(ipaddress.ip_address(value)) for value in addresses]
        cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
                .serial_number(x509.random_serial_number()).public_key(key.public_key())
                .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=365))
                .add_extension(x509.SubjectAlternativeName(names), critical=False)
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                .sign(key, hashes.SHA256()))
        keyfile.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                             serialization.NoEncryption()))
        certfile.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certfile, keyfile)
    fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(certfile.read_text())).hexdigest()
    print("HTTPS certificate:", certfile, "SHA256", fingerprint, flush=True)
    return context


class WorkbenchServer(ThreadingHTTPServer):
    tls = None

    def finish_request(self, request, client_address):
        request.settimeout(15)
        try:
            if request.recv(1, socket.MSG_PEEK) == b"\x16":
                if self.tls:
                    with self.tls.wrap_socket(request, server_side=True) as secure:
                        super().finish_request(secure, client_address)
            elif client_address[0] in ("127.0.0.1", "::1"):
                super().finish_request(request, client_address)
            else:
                request.sendall(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\nUse HTTPS for LAN access.")
        except (ssl.SSLError, TimeoutError, ConnectionError):
            return
