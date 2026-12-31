import sys
import zipfile
from pathlib import Path

import server
from source_bundle import write_member


def put_site(archive):
    files = ["update_guard.py", "version.json", "access.py", "bench_all.py", "bench_catalog.py", "bench_dspine.py", "bench_fallback.py",
             "build-dspine.cmd", "index.html", "lan_tls.py", "LanClient.cs", "make_client.py",
             "engine_storage.py", "engine_versions.py", "model_library.py", "model_download.py", "performance.py", "server.py", "start-workbench.bat", "strata-template.json"]
    for name in files:
        write_member(archive, server.HERE / name, "workbench/" + name)
    for name in ("info.md", "启动控制台.bat", "生成局域网入口.cmd"):
        archive.write(server.ROOT / name, name)
    for runtime, target in [(server.RUNTIME, server.RUNTIME.name), (server.DSPINE_EXE.parent, "dspine-runtime")]:
        for item in runtime.iterdir():
            if item.name in ("llama-server.exe", "LICENSE-LLVM-OpenMP") or (
                    item.suffix == ".dll" and (not item.name.endswith("-impl.dll") or item.name=="llama-server-impl.dll")):
                archive.write(item, target + "/" + item.name)
    archive.write(server.ROOT / "dspine-source/LICENSE", "dspine-runtime/LICENSE")
    redistributable = server.ROOT / "logs/dspine/msvc/VC/Tools/MSVC/14.38.33130/bin/Hostx64/x64"
    for name in ("msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll"):
        archive.write(redistributable / name, server.RUNTIME.name + "/" + name)
    for name in ("vcruntime140.dll", "vcruntime140_1.dll"):
        archive.write(Path(sys.base_prefix) / name, server.RUNTIME.name + "/" + name)


def put_python(archive):
    runtime = Path(sys.base_prefix)
    for name in ("python.exe", "python3.dll", "python313.dll", "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt"):
        archive.write(runtime / name, "python/" + name)
    archive.writestr("python/python313._pth", ".\nDLLs\nLib\nLib/site-packages\n../workbench\n")
    for path in (runtime / "DLLs").iterdir():
        if path.suffix in (".pyd", ".dll") and path.name not in ("_tkinter.pyd", "tk86t.dll", "tcl86t.dll"):
            archive.write(path, "python/DLLs/" + path.name)
    packages = ("cryptography", "cffi", "psutil", "_cffi_backend", "pycparser", "typing_extensions")
    for path in (runtime / "Lib").rglob("*"):
        parts = path.relative_to(runtime / "Lib").parts
        if not path.is_file() or any(name in parts for name in ("__pycache__", "test", "tests", "idlelib",
                                                                 "tkinter", "turtledemo", "ensurepip", "venv")):
            continue
        if parts[0] == "site-packages":
            if not parts[1].startswith(packages) or (path.suffix not in (".py", ".pyd", ".dll") and
                                                     not path.name.startswith(("LICENSE", "NOTICE"))):
                continue
        elif path.suffix != ".py":
            continue
        archive.write(path, "python/Lib/" + "/".join(parts))


if __name__ == "__main__":
    target = Path(sys.argv[1])
    with zipfile.ZipFile(target, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=3) as archive:
        put_site(archive)
        put_python(archive)
    with zipfile.ZipFile(target) as archive:
        assert not archive.testzip()
        assert not any(name.lower().endswith((".gguf", ".log", ".sqlite", ".pem", ".cer", ".key", ".part",
                                             "config.json", "auth.json", "benchmarks.json", "context-speeds.json"))
                       or name.startswith("logs/") for name in archive.namelist())
        print(len(archive.namelist()), target.stat().st_size)
