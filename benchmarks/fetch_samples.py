"""Fetch real official EasyEDA Pro `.eprj3` benchmark boards into `benchmarks/samples/`.

Usage:
    uv run python benchmarks/fetch_samples.py
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

SAMPLES: list[dict[str, str]] = [
    {
        "name": "case-01-eprj3-example",
        "repo": "https://github.com/easyeda/easyeda-eprj3-format.git",
        "subdir": "example/eprj3-example",
        "description": "Official 2-layer .eprj3 reference project (12 components, 2 GND pours)",
    },
    {
        "name": "case-02-ra6e2-mcu",
        "repo": "https://github.com/easyeda/easyeda-viewer.git",
        "subdir": "samples/RA6E2-eprj3",
        "description": "Renesas RA6E2 2-layer MCU devboard (Apache-2.0, Top+Bottom components, 92 silkscreen strings)",
    },
    {
        "name": "case-03-rev3-4layer",
        "repo": "https://github.com/easyeda/using-easyeda-cli-to-design-pcb-with-ai.git",
        "subdir": "board/rev3-4layer",
        "description": "Real 4-layer board (295 components, 2475 tracks, 380 vias, Top/Inner1/Inner2/Bottom pours)",
    },
]


def fetch_sample(sample: dict[str, str], dest_root: Path) -> Path:
    dest_dir = dest_root / sample["name"]
    if dest_dir.exists():
        print(f"[SKIP] {sample['name']} already exists at {dest_dir}")
        return dest_dir

    print(f"[FETCH] {sample['name']} <- {sample['repo']} ({sample['subdir']})")
    with tempfile.TemporaryDirectory(prefix="pcb_eye_fetch_") as tmp:
        tmp_path = Path(tmp) / "repo"
        subprocess.run(
            [
                "git",
                "clone",
                "--depth",
                "1",
                "--filter=blob:none",
                "--sparse",
                sample["repo"],
                str(tmp_path),
            ],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(tmp_path), "sparse-checkout", "set", sample["subdir"]],
            check=True,
        )
        src_dir = tmp_path / sample["subdir"]
        shutil.copytree(src_dir, dest_dir)
    print(f"[OK]   {sample['name']} -> {dest_dir}")
    return dest_dir


def main() -> int:
    dest_root = Path(__file__).resolve().parent / "samples"
    dest_root.mkdir(parents=True, exist_ok=True)
    for sample in SAMPLES:
        fetch_sample(sample, dest_root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
