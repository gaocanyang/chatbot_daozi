# -*- coding: utf-8 -*-
r"""把一个 GGUF 模型文件按 Modelfile14.txt 的人格、对话模板和参数导入 Ollama。

用法:
    python import_model.py --gguf 路径\daozi14-sft.gguf --name daozi14-sft
    python import_model.py --gguf 路径\x.gguf --name x --modelfile 别的.Modelfile --force

做的事：在 GGUF 同目录下生成一份 Modelfile（把原 Modelfile 里唯一的 FROM 行换成这个 GGUF），
再执行 ollama create，最后通过接口回读确认。Ollama 会把文件复制进模型库，所以导入期间
磁盘要放得下两份；导入成功后 GGUF 原文件可以删。
"""
import argparse
import json
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_MODELFILE = HERE.parent.parent / "Modelfile14.txt"
ANSI = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")


def main():
    ap = argparse.ArgumentParser(description="把 GGUF 文件按人格 Modelfile 导入 Ollama")
    ap.add_argument("--gguf", type=Path, required=True, help="要导入的 .gguf 文件")
    ap.add_argument("--name", required=True, help="Ollama 模型名，如 daozi14-sft")
    ap.add_argument("--modelfile", type=Path, default=DEFAULT_MODELFILE, help="提供人格、模板和参数的 Modelfile")
    ap.add_argument("--force", action="store_true", help="覆盖同名模型")
    args = ap.parse_args()

    gguf = args.gguf.resolve()
    if not gguf.is_file():
        sys.exit(f"找不到文件: {gguf}")
    lines = args.modelfile.read_text(encoding="utf-8").splitlines(keepends=True)
    from_idx = [i for i, line in enumerate(lines) if line.startswith("FROM ")]
    if len(from_idx) != 1:
        sys.exit(f"{args.modelfile} 里应当有且只有一行 FROM，实际 {len(from_idx)} 行")
    lines[from_idx[0]] = "FROM " + gguf.as_posix() + "\n"
    modelfile = gguf.with_suffix(".Modelfile")
    modelfile.write_text("".join(lines), encoding="utf-8")  # 不带 BOM

    cmd = ["ollama", "create"] + (["--force"] if args.force else []) + [args.name, "-f", str(modelfile)]
    print(" ".join(cmd), flush=True)
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    tail = [ANSI.sub("", l).strip() for l in (r.stdout + r.stderr).splitlines()]
    for line in [l for l in tail if l][-6:]:
        print("  " + line)
    if r.returncode:
        sys.exit(r.returncode)

    req = urllib.request.Request("http://127.0.0.1:11434/api/show",
                                 json.dumps({"model": args.name}).encode(), {"Content-Type": "application/json"})
    info = json.loads(urllib.request.urlopen(req, timeout=30).read())
    weights = [l for l in info.get("layers", []) if "model" in json.dumps(l)]
    print(f"已导入 {args.name}: {info.get('details', {}).get('parameter_size')}，"
          f"量化 {info.get('details', {}).get('quantization_level')}，"
          f"文件 {gguf.stat().st_size / 2**30:.2f} GiB")


if __name__ == "__main__":
    main()
