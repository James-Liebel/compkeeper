# Copyright 2026 James Liebel
# Licensed under the Apache License, Version 2.0. See LICENSE.
"""`ck preflight`: before you push a notebook, check that every /kaggle/input path its code reads is attached.

Kaggle runs a notebook even when kernel-metadata.json leaves out a dataset, model, competition or notebook that the
code reads. The folder just isn't there, so the run falls back to something else or crashes hours in, after the GPU
time is spent. This reads the code file (and the local .py modules it imports), finds every /kaggle/input path it can
work out without running anything, and compares them with the sources in kernel-metadata.json. A path it can't work
out is reported as not checked; it never guesses.

Local files only. With remote=True it also asks Kaggle (read-only, through the adapter) whether each source exists,
whether you can read it, and whether the files the code reads are in it.
"""

from __future__ import annotations

import ast
import fnmatch
import json
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path

from .adapter import accelerator_of
from .errors import CkError, UsageError

INPUT = "/kaggle/input"
METADATA = "kernel-metadata.json"

# Each source list in kernel-metadata.json, the kind of source it holds, and the folder of the current mount layout.
FIELDS = {
    "competition_sources": ("competition", "competitions"),
    "dataset_sources": ("dataset", "datasets"),
    "model_sources": ("model", "models"),
    "kernel_sources": ("notebook", "notebooks"),
}
KIND_FIELD = {kind: name for name, (kind, _) in FIELDS.items()}
LAYOUT_DIR = {folder: kind for kind, folder in FIELDS.values()}

# What the official kaggle CLI accepts when it pushes (kaggle_api_extended.kernels_push).
LANGUAGES = ("python",)
KERNEL_TYPES = ("script", "notebook")
PINNING_TYPES = ("original", "latest")
RETIRED_SHAPES = {  # the kaggle CLI warns about these; Kaggle runs the session on something else
    "nvidiateslap100": "Kaggle runs it on the default GPU (NvidiaTeslaT4) instead.",
    "tpuv38": "Kaggle runs it on the default TPU (TpuV5E8) instead.",
    "tpu1vmv38": "Kaggle runs it on the default TPU (TpuV5E8) instead.",
    "tpuv232": "Kaggle runs it on CPU instead, with no accelerator at all.",
    "tpuv2256": "Kaggle runs it on CPU instead, with no accelerator at all.",
}

# A part of a path that ck can't work out without running the code is kept between these two characters.
DYN, DYN_END = "\x00", "\x01"
PATH_RE = re.compile(r"/kaggle/input(?:\x00[^\x01]*\x01|[^\s'\"`;|&<>()\[\],\x00\x01])*")
DYNAMIC_SEG = re.compile(r"[\x00*?\[{$]")

JOIN_CALLS = {"os.path.join", "path.join", "posixpath.join", "osp.join", "join", "opj"}
PATH_CALLS = {"Path", "pathlib.Path", "PurePath", "PurePosixPath", "PosixPath", "pathlib.PurePosixPath"}
SAME_VALUE_CALLS = {"str", "os.fspath", "os.path.abspath", "os.path.normpath", "os.path.realpath", "fspath"}
SAME_VALUE_METHODS = {"as_posix", "resolve", "absolute", "expanduser"}
RUN_CALLS = ("system", "run", "call", "check_call", "check_output", "Popen", "getoutput", "getstatusoutput")
HUB_CALLS = {"dataset_download": "dataset", "model_download": "model", "competition_download": "competition"}
HUB_DOWNLOADS = ("hf_hub_download", "snapshot_download")

GPU_SIGN = re.compile(
    r"\.cuda\(|[\"']cuda(?::\d+)?[\"']|\bvllm\b|nvidia-smi|\bcupy\b|\bcudf\b|\bcuml\b|gpu_hist|"
    r"task_type\s*=\s*[\"']GPU"
)
TPU_SIGN = re.compile(r"torch_xla|TPUStrategy|TPUClusterResolver|jax\.devices\(\s*[\"']tpu|xla_device\(")
ML_IMPORT = re.compile(
    r"^\s*(?:import|from)\s+(?:torch|tensorflow|jax|keras|transformers|vllm|cupy|cudf|cuml|xgboost|lightgbm|"
    r"catboost|sentence_transformers|timm|accelerate|peft|unsloth|llama_cpp|flax|paddle|mxnet)\b",
    re.M,
)
PIP_RE = re.compile(r"(?:^|[\s;&|(])(?:python3?\s+-m\s+)?(?:uv\s+)?pip3?\s+install\s+(.*)")
NET_RE = re.compile(
    r"\b(?:apt-get|apt|conda|mamba)\s+install\b|\bgit\s+clone\s+(?:https?|git)://|\b(?:wget|curl)\b[^\n]*https?://|"
    r"\b(?:huggingface-cli|hf)\s+download\b"
)


@dataclass
class Source:
    kind: str  # competition | dataset | model | notebook
    ref: str  # as written in kernel-metadata.json
    mounts: list[tuple[str, ...]]  # folders under /kaggle/input: the current layout, then the older one
    paths: int = 0  # paths in the code that read it
    maybe: bool = False  # a path ck couldn't work out may read it
    via: str = ""  # read another way: "kagglehub" (a download call names it) or "import" (a utility script)
    remote: str | None = None  # ok | missing | forbidden, with --remote
    files: list[str] | None = None
    truncated: bool = False

    def show(self) -> dict:
        return {
            "kind": self.kind,
            "ref": self.ref,
            "field": KIND_FIELD[self.kind],
            "mount": "/".join((INPUT, *self.mounts[0])),
            "older_mount": "/".join((INPUT, *self.mounts[1])),
            "paths": self.paths,
            "used": bool(self.paths or self.via),
            "used_via": self.via or None,
            "maybe_used": self.maybe,
            "remote": self.remote,
            "remote_files": None if self.files is None else len(self.files),
        }


def mounts(kind: str, ref: str) -> list[tuple[str, ...]]:
    """Where a source appears in a running notebook. Kaggle mounts each attached source under /kaggle/input:

    - current layout: competitions/<slug>, datasets/<owner>/<slug>, models/<owner>/<model>/<framework>/<variation>/
      <version>, notebooks/<owner>/<slug>
    - older layout (notebooks made before it, and still common in code): <slug> for competitions, datasets and
      notebooks, and <model>/<framework>/<variation>/<version> for models.

    A version in a dataset or notebook source ("owner/slug/3") picks what is mounted, not where.
    """
    parts = tuple(ref.lower().split("/"))
    folder = FIELDS[KIND_FIELD[kind]][1]
    if kind == "competition":
        return [(folder, parts[0]), (parts[0],)]
    if kind == "model":
        return [(folder, *parts), parts[1:]]
    return [(folder, parts[0], parts[1]), (parts[1],)]


# ---------------------------------------------------------------------------------------------------------------
# Reading the code
# ---------------------------------------------------------------------------------------------------------------
def _dyn(label: str) -> str:
    return DYN + "{" + re.sub(r"[/\s\x00\x01]+", " ", label).strip()[:40] + "}" + DYN_END


def _label(node) -> str:
    try:
        return ast.unparse(node)
    except Exception:  # pragma: no cover - ast.unparse handles every node the parser makes
        return "?"


def _dotted(node) -> str:
    """os.path.join for the call os.path.join(...); "" for anything that isn't a plain dotted name."""
    names = []
    while isinstance(node, ast.Attribute):
        names.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return ""
    return ".".join([node.id, *reversed(names)])


def _join(parts: list[str]) -> str:
    """os.path.join on the pieces: a piece that starts with / starts again from there."""
    out = ""
    for p in parts:
        if p.startswith("/"):
            out = p
        elif out:
            out = out.rstrip("/") + "/" + p
        else:
            out = p
    return out


class _Values:
    """Works out the string an expression builds, where that needs no running: literals, f-strings, +, %, .format,
    os.path.join, Path(...) / "x", and names assigned once. Unknown parts are kept as markers (see _dyn)."""

    def __init__(self, names: dict[str, str], modules: dict[str, dict[str, str]]):
        self.names = names  # NAME -> its one value
        self.modules = modules  # alias of a local module -> its names

    def of(self, node) -> str | None:
        """The string, or None when this isn't a string ck can follow. A number counts as its text (fold = 0)."""
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
                return str(node.value)
            return node.value if isinstance(node.value, str) else None
        if isinstance(node, ast.JoinedStr):
            out = ""
            for part in node.values:
                if isinstance(part, ast.Constant):
                    out += str(part.value)
                else:
                    v = self.of(part.value) if part.format_spec is None and part.conversion == -1 else None
                    out += v if v is not None else _dyn(_label(part.value))
            return out
        if isinstance(node, ast.Name):
            return self.names.get(node.id)
        if isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name) and node.value.id in self.modules:
                return self.modules[node.value.id].get(node.attr)
            if node.attr == "parent":
                base = self.of(node.value)
                return base.rstrip("/").rsplit("/", 1)[0] if base and "/" in base else None
            return None
        if isinstance(node, ast.BinOp):
            return self._binop(node)
        if isinstance(node, ast.Call):
            return self._call(node)
        return None

    def _or_dyn(self, node) -> str:
        v = self.of(node)
        return v if v is not None else _dyn(_label(node))

    def _binop(self, node: ast.BinOp) -> str | None:
        left, right = self.of(node.left), self.of(node.right)
        if isinstance(node.op, ast.Add) and (left is not None or right is not None):
            return self._or_dyn(node.left) + self._or_dyn(node.right)
        if isinstance(node.op, ast.Div) and (left is not None or right is not None):  # Path(...) / "name"
            return _join([self._or_dyn(node.left), self._or_dyn(node.right)])
        if isinstance(node.op, ast.Mod) and left is not None:  # "/kaggle/input/%s" % name
            args = node.right.elts if isinstance(node.right, ast.Tuple) else [node.right]
            values = iter([self._or_dyn(a) for a in args])
            return re.sub(r"%(?:\([^)]*\))?[-#0 +]*\d*(?:\.\d+)?[sdrif]", lambda m: next(values, _dyn("?")), left)
        return None

    def _call(self, node: ast.Call) -> str | None:
        name = _dotted(node.func)
        args = [a for a in node.args if not isinstance(a, ast.Starred)]
        if name in JOIN_CALLS or name.endswith(".path.join"):
            if not args or all(self.of(a) is None for a in args):
                return None
            return _join([self._or_dyn(a) for a in args])
        if name in PATH_CALLS:
            if not args:
                return None
            if all(self.of(a) is None for a in args):
                return None
            return _join([self._or_dyn(a) for a in args])
        if name in SAME_VALUE_CALLS and len(args) == 1:
            return self.of(args[0])
        if isinstance(node.func, ast.Attribute):
            method, receiver = node.func.attr, node.func.value
            if method in SAME_VALUE_METHODS:
                return self.of(receiver)
            if method == "joinpath":
                base = self.of(receiver)
                return _join([base, *[self._or_dyn(a) for a in args]]) if base is not None else None
            if method == "join" and isinstance(receiver, ast.Constant) and isinstance(receiver.value, str):
                if len(args) == 1 and isinstance(args[0], (ast.List, ast.Tuple)):  # "/".join([...])
                    parts = [self._or_dyn(e) for e in args[0].elts]
                    return receiver.value.join(parts) if any(DYN not in p for p in parts) else None
            if method == "format":
                template = self.of(receiver)
                if template is None:
                    return None
                return self._format(template, args, node.keywords)
        return None

    def _format(self, template: str, args: list, keywords: list) -> str:
        positional = iter(args)
        by_name = {k.arg: k.value for k in keywords if k.arg}

        def field_value(m) -> str:
            key = m.group(1)
            if key == "":
                arg = next(positional, None)
            elif key.isdigit():
                arg = args[int(key)] if int(key) < len(args) else None
            else:
                arg = by_name.get(key.split(".")[0].split("[")[0])
            return self._or_dyn(arg) if arg is not None else _dyn(key or "?")

        return re.sub(r"\{([^{}!:]*)(?:![rsa])?(?::[^{}]*)?\}", field_value, template)


def _assigned_names(trees: list[ast.AST]) -> dict[str, list]:
    """NAME -> every expression assigned to it (x = ..., x: T = ..., a, b = ..., ...), in source order."""
    found: dict[str, list] = {}

    def put(target, value):
        if isinstance(target, ast.Name):
            found.setdefault(target.id, []).append(value)
        elif isinstance(target, (ast.Tuple, ast.List)):
            values = value.elts if isinstance(value, (ast.Tuple, ast.List)) else None
            for i, t in enumerate(target.elts):
                put(t, values[i] if values is not None and i < len(values) else None)

    for tree in trees:
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for t in node.targets:
                    put(t, node.value)
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                put(node.target, node.value)
            elif isinstance(node, (ast.AugAssign, ast.For, ast.AsyncFor, ast.comprehension)):
                put(node.target, None)  # changes from run to run: not one value
            elif isinstance(node, ast.NamedExpr):
                put(node.target, node.value)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                for item in node.items:
                    if item.optional_vars is not None:
                        put(item.optional_vars, None)
    return found


def _names(trees: list[ast.AST], imported: dict[str, str], modules: dict[str, dict[str, str]]) -> dict[str, str]:
    """The names that always hold the same string: assigned once (or always to the same value). Worked out a few
    times over, because one name is often built from another (MODEL_DIR = os.path.join(INPUT, "m"))."""
    assigned = _assigned_names(trees)
    names = {k: v for k, v in imported.items() if k not in assigned}
    for _ in range(6):
        values = _Values(names, modules)
        changed = False
        for name, exprs in assigned.items():
            got = {values.of(e) if e is not None else None for e in exprs}
            if len(got) == 1 and None not in got:
                value = got.pop()
                if names.get(name) != value:
                    names[name] = value
                    changed = True
        if not changed:
            break
    return names


@dataclass
class _Unit:
    """One piece of code: a .py file, or one notebook cell."""

    label: str  # run.py, or infer.ipynb cell 3
    python: str  # the Python text (shell lines blanked, so line numbers still match)
    shell: list[tuple[int, str]] = field(default_factory=list)  # (line, command) from ! lines and %%bash cells
    tree: ast.Module | None = None
    runs: list[str] = field(default_factory=list)  # %run helper.py

    def where(self, line: int) -> str:
        return f"{self.label}:{line}" if " cell " not in self.label else f"{self.label} line {line}"


SHELL_CELLS = ("%%bash", "%%sh", "%%script", "%%shell", "%%system")
PYTHON_CELLS = ("%%time", "%%timeit", "%%capture", "%%writefile", "%%prun")


def _cell(label: str, text: str) -> _Unit:
    """Split a notebook cell into Python and shell: !cmd, %pip and %%bash lines are shell."""
    lines = text.splitlines()
    first = next((ln.strip() for ln in lines if ln.strip()), "")
    if first.startswith("%%"):
        magic = first.split()[0]
        head = next(i for i, ln in enumerate(lines) if ln.strip())
        if magic in SHELL_CELLS:
            return _Unit(label, "", [(i + 1, ln) for i, ln in enumerate(lines) if i > head and ln.strip()])
        if magic not in PYTHON_CELLS:  # %%html, %%javascript...: no Python to read, paths by pattern only
            return _Unit(label, "", [(i + 1, ln) for i, ln in enumerate(lines) if i > head and ln.strip()])
        lines[head] = ""
    unit = _Unit(label, "")
    out = []
    for i, ln in enumerate(lines):
        stripped = ln.lstrip()
        if stripped.startswith(("!", "%")) and not stripped.startswith("%%"):
            command = stripped[1:]  # !pip install x, %pip install x
            magic, _, rest = command.partition(" ")
            if stripped.startswith("%") and magic == "run" and rest.strip():
                unit.runs.append(rest.split()[0])
            unit.shell.append((i + 1, command))
            out.append(ln[: len(ln) - len(stripped)] + "pass")
        else:
            out.append(ln)
    unit.python = "\n".join(out)
    return unit


def _notebook_units(path: Path, text: str) -> tuple[list[_Unit], str | None]:
    try:
        nb = json.loads(text)
        cells = nb["cells"]
    except (ValueError, KeyError, TypeError) as e:
        return [], f"{path.name} is not a notebook file ck can read ({str(e)[:80]})."
    units = []
    for i, cell in enumerate(cells, 1):
        if not isinstance(cell, dict) or cell.get("cell_type") != "code":
            continue
        source = cell.get("source", "")
        source = "".join(source) if isinstance(source, list) else str(source)
        units.append(_cell(f"{path.name} cell {i}", source))
    return units, None


class _Scan:
    """Everything the code reads: paths, shell commands, kagglehub handles, Hugging Face Hub downloads."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.paths: dict[str, list[str]] = {}  # path -> where it appears
        self.commands: list[tuple[str, str]] = []  # (command, where)
        self.handles: list[tuple[str, str, str]] = []  # (kind, handle, where): kagglehub.*_download calls
        self.hub: list[tuple[str, str]] = []  # (what, where): downloads from the Hugging Face Hub
        self.imported: set[str] = set()  # top-level modules imported that aren't local files (utility scripts)
        self.units: list[_Unit] = []
        self.scanned: list[str] = []
        self.notes: list[str] = []
        self._modules: dict[Path, dict[str, str]] = {}

    # -- files ----------------------------------------------------------------------------------------------
    def file(self, path: Path) -> dict[str, str]:
        """Read one code file (and, first, the local modules it imports). Returns its constant names."""
        path = path.resolve()
        if path in self._modules:
            return self._modules[path]
        self._modules[path] = {}  # an import cycle stops here
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as e:
            self.notes.append(f"Could not read {path.name}: {e}")
            return {}
        self.scanned.append(self._rel(path))
        if path.suffix.lower() == ".ipynb":
            units, problem = _notebook_units(path, text)
            if problem:
                self.notes.append(problem)
        else:
            units = [_Unit(self._rel(path), text)]
        for unit in units:
            try:
                unit.tree = ast.parse(unit.python or "")
            except SyntaxError as e:
                self.notes.append(f"{unit.label}: Python ck can't parse (line {e.lineno}); read its paths by pattern.")
                # still find literal /kaggle/input paths (and pip lines) in it, line by line
                unit.shell += [(i, ln) for i, ln in enumerate(unit.python.splitlines(), 1) if ln.strip()]
                unit.shell.sort()
                unit.python = ""
        trees = [u.tree for u in units if u.tree is not None]
        imported, modules = self._imports(path.parent, trees, [r for u in units for r in u.runs])
        names = _names(trees, imported, modules)
        values = _Values(names, modules)
        for unit in units:
            self.units.append(unit)
            if unit.tree is not None:
                self._walk(unit.tree, values, unit)
            for line, command in unit.shell:
                where = unit.where(line) if line else unit.label
                self.commands.append((command, where))
                self._add_paths(re.sub(r"\$\{?(\w+)\}?", lambda m: _dyn("$" + m.group(1)), command), where)
        self._modules[path] = names
        return names

    def _rel(self, path: Path) -> str:
        try:
            return path.relative_to(self.folder.resolve()).as_posix()
        except ValueError:
            return path.name

    def _local(self, base: Path, dotted: str) -> Path | None:
        """The .py file for a module in the notebook's own folder, if there is one."""
        rel = Path(*dotted.split("."))
        for p in (base / rel.with_suffix(".py"), base / rel / "__init__.py"):
            if p.is_file():
                return p
        return None

    def _imports(self, base: Path, trees: list, runs: list[str]) -> tuple[dict[str, str], dict[str, dict[str, str]]]:
        """Read the local modules these trees import. Returns (names they bring in, module alias -> its names)."""
        names: dict[str, str] = {}
        modules: dict[str, dict[str, str]] = {}
        for run in runs:
            p = (base / run).resolve()
            if p.is_file() and p.suffix == ".py":
                names.update(self.file(p))
        for tree in trees:
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        p = self._local(base, alias.name)
                        if p is None:
                            self.imported.add(alias.name.split(".")[0])
                        else:
                            got = self.file(p)
                            if alias.asname or "." not in alias.name:
                                modules[alias.asname or alias.name] = got
                elif isinstance(node, ast.ImportFrom):
                    start = base
                    for _ in range(max(0, node.level - 1)):
                        start = start.parent
                    module = node.module or ""
                    p = self._local(start, module) if module else None
                    if p is None and module and not node.level:
                        self.imported.add(module.split(".")[0])
                    if p is not None:
                        got = self.file(p)
                        for alias in node.names:
                            if alias.name in got:
                                names[alias.asname or alias.name] = got[alias.name]
                    for alias in node.names:  # from pkg import submodule
                        sub = self._local(start, f"{module}.{alias.name}" if module else alias.name)
                        if sub is not None:
                            modules[alias.asname or alias.name] = self.file(sub)
        return names, modules

    # -- what one tree reads ------------------------------------------------------------------------------
    def _walk(self, node, values: _Values, unit: _Unit) -> None:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            return  # a docstring or a bare string: it reads nothing
        if isinstance(node, ast.Call):
            self._call(node, values, unit)
        if isinstance(node, ast.expr) and not isinstance(node, (ast.Name, ast.Attribute)):
            v = values.of(node)
            if v is not None and INPUT in v:
                self._add_paths(v, unit.where(node.lineno))
                return
        for child in ast.iter_child_nodes(node):
            self._walk(child, values, unit)

    def _call(self, node: ast.Call, values: _Values, unit: _Unit) -> None:
        name = _dotted(node.func)
        where = unit.where(node.lineno)
        method = node.func.attr if isinstance(node.func, ast.Attribute) else name
        first = node.args[0] if node.args else None
        if method in HUB_CALLS and "kagglehub" in name and first is not None:
            handle = values.of(first)
            if handle is not None and DYN not in handle:
                self.handles.append((HUB_CALLS[method], handle, where))
        elif method == "from_pretrained" and first is not None:
            repo = values.of(first)
            if repo and DYN not in repo and not repo.startswith(("/", ".", "~")) and repo.count("/") <= 1:
                self.hub.append((f'from_pretrained("{repo}")', where))
        elif method in HUB_DOWNLOADS:
            self.hub.append((f"{method}(...)", where))
        elif method in RUN_CALLS and first is not None:
            if isinstance(first, (ast.List, ast.Tuple)):
                command = " ".join(values._or_dyn(e) for e in first.elts)
            else:
                command = values.of(first) or ""
            if command:
                self.commands.append((command, where))

    def _add_paths(self, text: str, where: str) -> None:
        for m in PATH_RE.finditer(text):
            path = m.group(0).rstrip(".:")
            spots = self.paths.setdefault(path, [])
            if where not in spots:
                spots.append(where)


# ---------------------------------------------------------------------------------------------------------------
# Checking
# ---------------------------------------------------------------------------------------------------------------
def _show(path: str) -> str:
    return path.replace(DYN, "").replace(DYN_END, "")


def _segments(path: str) -> list[str | None]:
    """The folders after /kaggle/input; None for one ck can't work out (it holds code, a glob or a variable)."""
    rest = path[len(INPUT) :]
    out: list[str | None] = []
    for seg in rest.split("/"):
        if seg in ("", "."):
            continue
        out.append(None if DYNAMIC_SEG.search(seg) or seg == ".." else seg)
    return out


def _item(check: str, status: str, detail: str, fix: str = "", where: str | list[str] = "") -> dict:
    where = (
        ", ".join(where[:3]) + (f" (+{len(where) - 3} more)" if len(where) > 3 else "")
        if isinstance(where, list)
        else where
    )
    return {"check": check, "status": status, "detail": detail, "fix": fix, "where": where}


def _bool(meta: dict, key: str, default: bool, findings: list) -> bool:
    """Like the kaggle CLI: true/false (any case) or a JSON boolean; anything else stops the push."""
    if key not in meta:
        return default
    v = meta[key]
    if isinstance(v, bool):
        return v
    if isinstance(v, str) and v.lower() in ("true", "false"):
        return v.lower() == "true"
    findings.append(
        _item("metadata", "fail", f"{key} is {v!r}; the kaggle CLI only accepts true or false.", f'Set "{key}": false')
    )
    return default


def _slugify(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")


def _source_problem(kind: str, ref) -> str:
    """Why the kaggle CLI (or Kaggle) would refuse this source string; "" when it is fine."""
    if not isinstance(ref, str) or not ref.strip():
        return "is not a name"
    parts = ref.split("/")
    if kind == "competition":
        return "" if len(parts) == 1 else "should be the competition's name only, as in its URL"
    if kind == "model":
        if len(parts) != 5 or not all(parts):
            return "should be owner/model/framework/variation/version"
        return "" if parts[4].isdigit() else "should end with a version number"
    if len(parts) not in (2, 3) or not parts[0] or not parts[1]:
        return "should be owner/slug (or owner/slug/version)"
    if len(parts) == 3 and not parts[2].isdigit():
        return "should end with a version number after owner/slug"
    return ""


def _check_metadata(meta: dict, folder: Path, findings: list) -> tuple[dict, list[Source], Path | None]:
    """The fields the kaggle CLI needs to push, the settings, and the sources."""
    kid, id_no = meta.get("id"), meta.get("id_no")
    if not kid and not id_no:
        findings.append(_item("metadata", "fail", "No id or id_no.", 'Add "id": "<your-username>/<notebook-slug>"'))
    elif kid and (not isinstance(kid, str) or kid.count("/") != 1 or not all(kid.split("/"))):
        findings.append(
            _item("metadata", "fail", f"id {kid!r} should be owner/notebook-slug (no version).", 'e.g. "alice/my-nb"')
        )
    title = meta.get("title")
    if title is not None and (not isinstance(title, str) or len(title) < 5):
        findings.append(_item("metadata", "fail", "title must be at least five characters.", "Give it a longer title."))
    elif not title:
        findings.append(
            _item("metadata", "warn", "No title. Kaggle needs one to create a new notebook.", 'Add "title": "..."')
        )
    elif isinstance(kid, str) and "/" in kid and _slugify(title) != kid.split("/")[1].lower():
        findings.append(
            _item(
                "metadata",
                "warn",
                f"title {title!r} makes the slug {_slugify(title)!r}, not {kid.split('/')[1]!r} from id. Kaggle may "
                "save it as a different notebook.",
                "Make the title match the id's slug (lowercase, spaces become dashes).",
            )
        )
    language = meta.get("language")
    if language not in LANGUAGES:
        findings.append(_item("metadata", "fail", f"language is {language!r}.", 'Set "language": "python"'))
    kernel_type = meta.get("kernel_type")
    if kernel_type not in KERNEL_TYPES:
        findings.append(
            _item("metadata", "fail", f"kernel_type is {kernel_type!r}.", 'Set "kernel_type" to "script" or "notebook"')
        )
    pinning = meta.get("docker_image_pinning_type")
    if pinning is not None and pinning not in PINNING_TYPES:
        findings.append(
            _item("metadata", "fail", f"docker_image_pinning_type is {pinning!r}.", "Use original or latest.")
        )

    code = None
    code_file = meta.get("code_file")
    if not code_file or not isinstance(code_file, str):
        findings.append(_item("metadata", "fail", "No code_file.", 'Add "code_file": "<your file>.ipynb" (or .py)'))
    else:
        path = folder / code_file
        if not path.is_file():
            findings.append(
                _item("metadata", "fail", f"code_file {code_file} doesn't exist in {folder}.", "Fix the name or path.")
            )
        else:
            code = path
            is_nb = path.suffix.lower() == ".ipynb"
            if kernel_type == "notebook" and not is_nb:
                findings.append(
                    _item(
                        "metadata",
                        "fail",
                        f"kernel_type is notebook but {code_file} isn't a .ipynb file.",
                        'Set "kernel_type": "script", or point code_file at the .ipynb.',
                    )
                )
            elif kernel_type == "script" and is_nb:
                findings.append(
                    _item(
                        "metadata",
                        "fail",
                        f"kernel_type is script but {code_file} is a notebook: Kaggle would run its JSON as Python.",
                        'Set "kernel_type": "notebook".',
                    )
                )

    gpu = _bool(meta, "enable_gpu", False, findings)
    tpu_flag = _bool(meta, "enable_tpu", False, findings)
    internet_set = "enable_internet" in meta
    internet = _bool(meta, "enable_internet", True, findings)  # the kaggle CLI sends true when it isn't set
    _bool(meta, "is_private", True, findings)
    shape = meta.get("machine_shape") or ""
    shape = shape if isinstance(shape, str) else ""
    accelerator = accelerator_of(shape, gpu, tpu_flag)
    if shape.lower() in RETIRED_SHAPES:
        findings.append(
            _item(
                "accelerator",
                "warn",
                f"machine_shape {shape} is retired. {RETIRED_SHAPES[shape.lower()]}",
                'Use a current one, e.g. "NvidiaTeslaT4", "NvidiaL4" or "TpuV5E8".',
            )
        )
    if shape and shape.lower().startswith("nvidia") and (tpu_flag or ("enable_gpu" in meta and not gpu)):
        findings.append(
            _item(
                "accelerator",
                "warn",
                f"machine_shape is {shape} but enable_gpu is {gpu} and enable_tpu is "
                f"{tpu_flag}. Kaggle decides which one wins.",
                "Make them agree: enable_gpu true, enable_tpu false.",
            )
        )
    elif shape and shape.lower().startswith("tpu") and gpu:
        findings.append(
            _item(
                "accelerator",
                "warn",
                f"machine_shape is {shape} but enable_gpu is true. The kaggle CLI runs it on TPU.",
                "Set enable_gpu false, or pick a GPU machine_shape.",
            )
        )
    elif gpu and tpu_flag and not shape:
        findings.append(
            _item(
                "accelerator",
                "warn",
                "Both enable_gpu and enable_tpu are true. The kaggle CLI runs it on TPU.",
                "Turn one off.",
            )
        )
    settings = {
        "kernel_type": kernel_type,
        "accelerator": accelerator,
        "machine_shape": shape,
        "internet": internet,
        "internet_set": internet_set,
    }

    sources: list[Source] = []
    for name, (kind, _) in FIELDS.items():
        refs = meta.get(name, [])
        if refs in (None, ""):
            continue
        if not isinstance(refs, list):
            findings.append(_item("metadata", "fail", f"{name} should be a list.", f'Write "{name}": ["..."]'))
            continue
        for ref in refs:
            why = _source_problem(kind, ref)
            if why:
                findings.append(_item("metadata", "fail", f"{name}: {ref!r} {why}.", f"Fix that entry in {name}."))
                continue
            sources.append(Source(kind, ref.strip(), mounts(kind, ref.strip())))
    return settings, sources, code


def _suggest(segs: list[str | None], sources: list[Source]) -> tuple[str, str]:
    """For a path no source mounts: what to attach, and a hint if a near match is attached."""
    literal = []
    for s in segs:
        if s is None:
            break
        literal.append(s)
    kind = LAYOUT_DIR.get(literal[0]) if literal else None
    need = MOUNT_DEPTH.get(kind or "", 0)
    if kind and len(literal) >= need:
        ref = "/".join(literal[1:need])
        fix = f'Add "{ref}" to {KIND_FIELD[kind]} in kernel-metadata.json.'
        near = [s.ref for s in sources if s.kind == kind and s.mounts[0][:-1] == tuple(literal[: need - 1])]
        if kind == "model" and near:
            return fix, f"Attached: {', '.join(near)}, a different version"
        near = [s.ref for s in sources if s.kind == kind and s.mounts[0][1:3] == tuple(literal[1:3])]
        if kind == "model" and near:
            return fix, f"Attached: {', '.join(near)}, a different variation or version"
        return fix, ""
    if not literal:
        return "", ""
    name = literal[0]
    models = [s.ref for s in sources if s.kind == "model" and s.mounts[1][0] == name]
    if models:
        return (
            "Attach the model version this path reads in model_sources (owner/model/framework/variation/version).",
            f"Attached: {', '.join(models)}, a different framework, variation or version",
        )
    lower = [s.ref for s in sources if any(m[0] == name.lower() or m[-1] == name.lower() for m in s.mounts)]
    if lower and name != name.lower():
        return "Kaggle folder names are lowercase: write the path in lowercase.", f"Attached: {', '.join(lower)}"
    return (
        f'Attach the dataset, competition or notebook whose slug is "{name}" (for a dataset: add "<owner>/{name}" to '
        "dataset_sources), or fix the path.",
        "",
    )


MOUNT_DEPTH = {"competition": 2, "dataset": 3, "notebook": 3, "model": 6}  # folders that name a source


def _match(path: str, sources: list[Source]) -> dict:
    """Which attached source mounts this path. Status: ok, missing, dynamic (ck can't tell: not checked), or root
    (/kaggle/input itself, like the os.walk in Kaggle's starter code: it reads no one source)."""
    segs = _segments(path)
    out = {"path": _show(path), "status": "missing", "source": None, "_raw": path}
    if not segs:
        out["status"] = "root"
        return out
    full, parents, maybe = [], [], []
    for s in sources:
        for m in s.mounts:
            head = segs[: len(m)]
            if None in head:  # a part ck can't work out falls inside the folder that names the source
                known = head[: head.index(None)]
                if tuple(known) == m[: len(known)]:
                    maybe.append(s)
                continue
            if tuple(head) != m[: len(head)]:
                continue
            if len(segs) >= len(m):
                full.append((s, segs[len(m) :]))
            else:
                parents.append(s)  # /kaggle/input/models/owner: the folder above one or more sources
    if full:
        source, rel = full[0]
        source.paths += 1
        out.update(status="ok", source=f"{source.kind} {source.ref}", _source=source, _rel=rel)
        return out
    for s in parents + maybe:
        s.maybe = True
    if parents:
        out["status"] = "ok"
        return out
    literal = segs[: segs.index(None)] if None in segs else segs
    kind = LAYOUT_DIR.get(literal[0]) if literal else None
    if maybe or not literal or (kind and len(literal) < MOUNT_DEPTH[kind]):
        out["status"] = "dynamic"
    return out


def _hub_matches(kind: str, handle: str, s: Source) -> bool:
    """A kagglehub handle names this source: owner/slug[/versions/N], or owner/model/framework/variation[/N]."""
    h = [p for p in handle.lower().split("/") if p and p != "versions"]
    r = s.ref.lower().split("/")
    if s.kind != kind:
        return False
    if kind == "competition":
        return h[:1] == r[:1]
    if kind == "model":
        return h[:4] == r[:4] and (len(h) < 5 or h[4] == r[4])
    return h[:2] == r[:2]


def _needs_internet(command: str) -> bool:
    m = PIP_RE.search(command)
    if m:
        return _pip_needs_internet(m.group(1))
    return bool(NET_RE.search(command))


PIP_VALUE_OPTIONS = {
    "-r", "--requirement", "-c", "--constraint", "-f", "--find-links", "-t", "--target", "-i", "--index-url",
    "--extra-index-url", "--prefix", "--root", "--src", "-e", "--editable", "--cache-dir", "--python",
    "--platform", "--python-version", "--only-binary", "--no-binary", "--progress-bar", "--implementation", "--abi",
}  # fmt: skip


def _pip_needs_internet(args: str) -> bool:
    """pip install needs the internet unless it has --no-index or installs only local files."""
    try:
        words = shlex.split(args.replace(DYN, " ").replace(DYN_END, " "))
    except ValueError:
        words = args.split()
    kept = []
    for w in words:
        if w in ("&&", "||", ";", "|") or w.startswith((">", "2>", "&&", ";", "|", "#")):
            break
        kept.append(w)
    if "--no-index" in kept:
        return False
    packages, skip = [], None
    for w in kept:
        if skip:
            if skip in ("-e", "--editable"):
                packages.append(w)
            if skip in ("-r", "--requirement", "-i", "--index-url", "--extra-index-url"):
                return True
            skip = None
            continue
        option = w.split("=", 1)[0]
        if option in PIP_VALUE_OPTIONS:
            if "=" in w:
                if option in ("-r", "--requirement", "-i", "--index-url", "--extra-index-url"):
                    return True
            else:
                skip = option
            continue
        if w.startswith("-") or w.startswith("{"):
            continue
        packages.append(w)
    local = ("/", "./", "../", "~", "file:", "$")
    return any(not (p.startswith(local) or p == "." or p.endswith((".whl", ".tar.gz", ".zip"))) for p in packages)


def _first_sign(units: list[_Unit], pattern: re.Pattern, skip_line: str = "") -> str:
    """Where the code first matches pattern (Python lines and shell lines such as !nvidia-smi), or ""."""
    for unit in units:
        lines = [(i, ln.split("#", 1)[0]) for i, ln in enumerate(unit.python.splitlines(), 1)]
        for i, code in sorted(lines + [(i, cmd) for i, cmd in unit.shell if i]):
            if pattern.search(code) and not (skip_line and skip_line in code):
                return unit.where(i)
    return ""


def _check_settings(scan: _Scan, settings: dict, sources: list[Source], findings: list) -> None:
    internet, accelerator = settings["internet"], settings["accelerator"]
    if not internet:
        for command, where in scan.commands:
            if _needs_internet(command):
                findings.append(
                    _item(
                        "internet",
                        "warn",
                        f"`{_show(command).strip()[:80]}` needs the internet, but enable_internet is false: it fails "
                        "and the run goes on without it.",
                        "Attach the wheels as a dataset and use pip install --no-index --find-links /kaggle/input/..., "
                        "or set enable_internet true.",
                        where,
                    )
                )
        for what, where in scan.hub:
            findings.append(
                _item(
                    "internet",
                    "warn",
                    f"{what} downloads from the Hugging Face Hub, but enable_internet is false.",
                    "Attach the model as a Kaggle model or dataset and load it from its /kaggle/input path.",
                    where,
                )
            )
    elif any(s.kind == "competition" for s in sources):
        findings.append(
            _item(
                "internet",
                "note",
                "Internet is on" + ("" if settings["internet_set"] else " (not set: the kaggle CLI sends true)") + ". "
                "Most code competitions only score notebooks with internet off.",
                'If you will submit this notebook, set "enable_internet": false.',
            )
        )
    gpu_at = _first_sign(scan.units, GPU_SIGN, skip_line="is_available")
    tpu_at = _first_sign(scan.units, TPU_SIGN)
    if gpu_at and accelerator == "cpu":
        findings.append(
            _item(
                "accelerator",
                "warn",
                "The code uses CUDA but the notebook runs without a GPU.",
                'If it needs one, set "enable_gpu": true or a GPU machine_shape (e.g. "NvidiaTeslaT4").',
                gpu_at,
            )
        )
    if tpu_at and accelerator != "tpu":
        findings.append(
            _item(
                "accelerator",
                "warn",
                "The code uses a TPU but the notebook doesn't run on one.",
                'Set "machine_shape": "TpuV5E8".',
                tpu_at,
            )
        )
    if accelerator in ("gpu", "tpu") and not gpu_at and not tpu_at:
        text = "\n".join(u.python for u in scan.units)
        if not ML_IMPORT.search(text):
            findings.append(
                _item(
                    "accelerator",
                    "note",
                    f"{accelerator.upper()} is on, but ck found no library in the code that "
                    "uses it. The run spends quota anyway.",
                    f"If it doesn't need the {accelerator.upper()}, turn it off.",
                )
            )


def _check_remote(adapter, sources: list[Source], matched: list[dict], findings: list) -> dict:
    """Ask Kaggle (read-only) whether each source is there and readable, and holds the files the code reads."""
    if adapter is None:
        return {"asked": False, "skipped": "demo folder: ck doesn't call Kaggle here"}
    for s in sources:
        try:
            got = adapter.input_files(s.kind, s.ref)
        except CkError as e:
            findings.append(
                _item("remote", "warn", f"Couldn't ask Kaggle: {e.message}", e.fix or "Try again with --remote later.")
            )
            return {"asked": False, "skipped": e.message, "fix": e.fix}
        s.remote, s.files, s.truncated = got.status, got.files, got.truncated
        if got.status == "missing":
            findings.append(
                _item(
                    "remote source",
                    "fail",
                    f"Kaggle has no {s.kind} {s.ref}, or you can't see it.",
                    f"Check the name on kaggle.com and fix it in {KIND_FIELD[s.kind]}.",
                )
            )
        elif got.status == "forbidden":
            fix = (
                f"Join the competition and accept its rules: https://www.kaggle.com/competitions/{s.ref}/rules"
                if s.kind == "competition"
                else "Ask the owner for access, or use your own copy."
            )
            findings.append(_item("remote source", "fail", f"You may not read {s.kind} {s.ref}.", fix))
    for m in matched:
        s, rel = m.get("_source"), m.get("_rel")
        if s is None or not rel or s.remote != "ok" or s.files is None:
            continue
        m["remote"] = _file_status(rel, s.files, s.truncated)
        if m["remote"] == "missing":
            findings.append(
                _item(
                    "remote file",
                    "fail",
                    f"{'/'.join(x or '*' for x in rel)} isn't in {s.kind} {s.ref}.",
                    "Check the file name and folder, or attach the version that has it.",
                    m["where"],
                )
            )
        elif m["remote"] == "no match":
            findings.append(
                _item(
                    "remote file",
                    "warn",
                    f"No file in {s.kind} {s.ref} matches {'/'.join(x or '*' for x in rel)}.",
                    "Check the file name pattern.",
                    m["where"],
                )
            )
    return {"asked": True, "skipped": None}


def _file_status(rel: list[str | None], files: list[str], truncated: bool) -> str:
    """ok when the path is a file or folder in the source; a part ck can't work out matches anything."""
    if None in rel:
        pattern = "/".join(x if x is not None else "*" for x in rel)
        names = set(files) | {"/".join(f.split("/")[:i]) for f in files for i in range(1, f.count("/") + 1)}
        return (
            "ok" if any(fnmatch.fnmatchcase(n, pattern) for n in names) else "not checked" if truncated else "no match"
        )
    want = "/".join(x for x in rel if x is not None)
    if want in files or any(f.startswith(want + "/") for f in files):
        return "ok"
    return "not checked" if truncated else "missing"


def run(folder, adapter=None, remote: bool = False) -> dict:
    """Check one notebook folder (the one `kaggle kernels push -p` takes). Local only unless remote=True."""
    folder = Path(folder)
    meta_path = folder if folder.name == METADATA else folder / METADATA
    if not meta_path.is_file():
        raise UsageError(
            f"No {METADATA} in {folder}.",
            "Pass the notebook folder you push with kaggle kernels push -p <folder>, or create the file there: "
            "kaggle kernels init -p <folder>",
        )
    folder = meta_path.resolve().parent
    findings: list[dict] = []
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8-sig"))
    except (ValueError, UnicodeDecodeError) as e:
        meta = None
        findings.append(_item("metadata", "fail", f"{METADATA} isn't valid JSON: {str(e)[:120]}", "Fix the JSON."))
    if meta is not None and not isinstance(meta, dict):
        meta = None
        findings.append(_item("metadata", "fail", f"{METADATA} should hold one JSON object.", "Fix the JSON."))
    if meta is None:
        return _result(folder, None, {}, [], [], findings, {"asked": False, "skipped": "metadata unreadable"}, [])

    settings, sources, code = _check_metadata(meta, folder, findings)
    scan = _Scan(folder)
    if code is not None:
        scan.file(code)
    for note in scan.notes:
        findings.append(_item("code", "note", note, "ck reads what it can; paths in that part may be missed."))

    matched = []
    for path, where in scan.paths.items():
        m = _match(path, sources)
        m["where"] = where
        matched.append(m)
    for kind, handle, where in scan.handles:
        hits = [s for s in sources if _hub_matches(kind, handle, s)]
        for s in hits:
            s.via = s.via or "kagglehub"
        if not hits:
            findings.append(
                _item(
                    "kagglehub",
                    "warn",
                    f'kagglehub {kind}_download("{handle}") names a {kind} that isn\'t in {KIND_FIELD[kind]}. '
                    + ("With internet off it can't download it." if not settings["internet"] else ""),
                    f"Add it to {KIND_FIELD[kind]} so Kaggle mounts it before the run.",
                    where,
                )
            )
    missing: dict[tuple[str, str], list[dict]] = {}  # one finding per source to attach, however many paths need it
    for m in matched:
        if m["status"] == "missing":
            missing.setdefault(_suggest(_segments(m["_raw"]), sources), []).append(m)
    for (fix, hint), group in missing.items():
        first = min(group, key=lambda m: len(m["path"]))
        more = f" (and {len(group) - 1} more path{'s' if len(group) > 2 else ''} under it)" if len(group) > 1 else ""
        findings.append(
            _item(
                "missing input",
                "fail",
                f"{first['path']}{more} is read, but no attached source mounts it." + (f" {hint}." if hint else ""),
                fix or "Attach the source that holds it in kernel-metadata.json.",
                [w for m in group for w in m["where"]],
            )
        )
    for m in matched:
        if m["status"] == "dynamic":
            findings.append(
                _item(
                    "dynamic path",
                    "note",
                    f"{m['path']}: part of the folder is worked out at run time, so ck didn't check it.",
                    "",
                    m["where"],
                )
            )
    for s in sources:  # a notebook attached as a utility script is read by `import its_slug`, not by a path
        if s.kind == "notebook" and s.ref.split("/")[1].lower().replace("-", "_") in scan.imported:
            s.via = s.via or "import"
    for s in sources:
        if s.paths or s.via:
            continue
        if s.maybe:
            findings.append(
                _item(
                    "unused source",
                    "note",
                    f"{s.kind} {s.ref} isn't read by any path ck could work out (a path it couldn't may read it).",
                    "",
                )
            )
        else:
            findings.append(
                _item(
                    "unused source",
                    "warn",
                    f"{s.kind} {s.ref} is attached but no path in the code reads it "
                    f"(it mounts at {'/'.join((INPUT, *s.mounts[0]))}).",
                    f"Remove it from {KIND_FIELD[s.kind]}, or check the path the code uses.",
                )
            )
    _check_settings(scan, settings, sources, findings)
    remote_info = {"asked": False, "skipped": "not asked (add --remote)"}
    if remote:
        remote_info = _check_remote(adapter, sources, matched, findings)
    return _result(folder, code, settings, sources, matched, findings, remote_info, scan.scanned)


def _result(folder, code, settings, sources, matched, findings, remote_info, scanned) -> dict:
    order = {"fail": 0, "warn": 1, "note": 2}
    findings.sort(key=lambda f: order[f["status"]])
    counts = {k: sum(1 for f in findings if f["status"] == k) for k in order}
    status = "fail" if counts["fail"] else "warn" if counts["warn"] else "ok"
    paths = []
    for m in matched:
        row = {k: v for k, v in m.items() if not k.startswith("_")}
        paths.append(row)
    return {
        "folder": str(folder),
        "code_file": str(code) if code else None,
        "scanned": scanned,
        "settings": settings,
        "sources": [s.show() for s in sources],
        "paths": paths,
        "findings": findings,
        "counts": counts,
        "remote": remote_info,
        "status": status,
        "ok": status != "fail",
    }
