import hashlib
import os
import ssl
import subprocess
import tempfile
from pathlib import Path

import server


def build():
    source = (server.HERE / "LanClient.cs").read_text(encoding="utf8")
    public = server.ACCESS.path.parent / f"workbench-{server.LAN_IP}.cer"
    fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(public.read_text())).hexdigest().upper()
    target = server.ROOT / "局域网工作台.exe"
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "LanClient.cs"
        path.write_text(source.replace("SERVER_ADDRESS", server.LAN_IP)
                        .replace("SERVER_FINGERPRINT", fingerprint)
                        .replace("SERVER_PORT", str(server.DEFAULT_PORT)), encoding="utf-8-sig")
        subprocess.run([str(compiler), "/nologo", "/target:winexe", "/optimize+",
                        "/reference:System.Windows.Forms.dll", "/out:"+str(target), str(path)], check=True)
    subprocess.run([str(target), "--check"], check=True, timeout=30)
    print(target)


if __name__ == "__main__":
    build()
