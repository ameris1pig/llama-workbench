"""Pack console-only overlay zip (no engines, no local secrets)."""
import json
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PUBLIC_FILES = (
    "CHANGELOG.md",
    "LanClient.cs",
    "access.py",
    "bench_all.py",
    "bench_catalog.py",
    "bench_contexts.py",
    "bench_dspine.py",
    "bench_fallback.py",
    "build-dspine.cmd",
    "engine_storage.py",
    "engine_versions.py",
    "fix-lan-ADMIN.bat",
    "index.html",
    "lan_tls.py",
    "make_client.py",
    "model_download.py",
    "model_library.py",
    "open-lan.bat",
    "performance.py",
    "server.py",
    "start-workbench.bat",
    "strata-template.json",
    "version.json",
)


def files():
    names = [HERE / name for name in PUBLIC_FILES]
    for name in ("info.md", "启动控制台.bat", "生成局域网入口.cmd"):
        p = ROOT / name
        if p.exists():
            names.append(p)
    return names


def pack(target: Path):
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target.unlink()
    with zipfile.ZipFile(target, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        archive.writestr("README-升级.txt",
                         "解压到控制台根目录（含 workbench 文件夹的那一层），覆盖同名文件。\n"
                         "不要覆盖 workbench/config.json。引擎目录不用动。\n"
                         "覆盖后重新双击 启动控制台.bat（若 8090 已在跑，先关掉 llama-workbench-backend）。\n")
        for path in files():
            if path.parent == HERE:
                archive.write(path, "workbench/" + path.name)
            else:
                archive.write(path, path.name)
    with zipfile.ZipFile(target) as archive:
        assert not archive.testzip()
        print(len(archive.namelist()), target.stat().st_size)


if __name__ == "__main__":
    import sys
    ver = json.loads((HERE / "version.json").read_text(encoding="utf-8")).get("version", "0.0.0")
    pack(Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / ("Workbench-Console-%s.zip" % ver)))
