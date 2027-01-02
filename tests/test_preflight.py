"""`ck preflight`: every /kaggle/input path the code reads must be mounted by a source in kernel-metadata.json.

Invented notebooks and sources only (owner alice, competition example-comp). Kaggle is always the fake adapter.
"""

import json

import pytest

from compkeeper import preflight
from compkeeper.adapter import FakeAdapter, InputFiles, KaggleAdapter
from compkeeper.cli import main
from compkeeper.errors import ApiError, AuthError, UsageError

META = {
    "id": "alice/infer-example",
    "title": "infer example",
    "code_file": "run.py",
    "language": "python",
    "kernel_type": "script",
    "is_private": True,
    "enable_gpu": False,
    "enable_internet": False,
    "competition_sources": ["example-comp"],
    "dataset_sources": [],
    "model_sources": [],
    "kernel_sources": [],
}


def folder(tmp_path, code="", notebook=None, files=None, **meta):
    """A notebook folder: kernel-metadata.json (META plus overrides) and run.py, or infer.ipynb from cell sources."""
    m = {**META, **meta}
    if notebook is not None:
        m["code_file"], m["kernel_type"] = "infer.ipynb", "notebook"
        cells = [{"cell_type": "code", "source": c, "outputs": []} for c in notebook]
        cells.insert(1, {"cell_type": "markdown", "source": "Reads /kaggle/input/not-code-just-text"})
        (tmp_path / "infer.ipynb").write_text(json.dumps({"cells": cells, "metadata": {}, "nbformat": 4}))
    else:
        (tmp_path / "run.py").write_text(code, encoding="utf-8")
    for name, text in (files or {}).items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    (tmp_path / "kernel-metadata.json").write_text(json.dumps(m), encoding="utf-8")
    return tmp_path


def check(tmp_path, code="", **kw):
    return preflight.run(folder(tmp_path, code, **kw))


def by_check(d, name):
    return [f for f in d["findings"] if f["check"] == name]


def paths(d):
    return {p["path"]: p["status"] for p in d["paths"]}


def test_literal_paths_in_both_mount_layouts_are_attached(tmp_path):
    code = (
        'import pandas as pd\n"""Docstrings that mention /kaggle/input/nothing are not reads."""\n'
        'train = pd.read_csv("/kaggle/input/competitions/example-comp/train.csv")\n'
        'test = pd.read_csv("/kaggle/input/example-comp/test.csv")  # older layout\n'
        'extra = open("/kaggle/input/datasets/alice/features/f.parquet")\n'
        'weights = "/kaggle/input/enc/pytorch/base/2/model.pt"\n'
        'prev = "/kaggle/input/notebooks/alice/train-nb/oof.npy"\n'
    )
    d = check(
        tmp_path,
        code,
        dataset_sources=["alice/features"],
        model_sources=["alice/enc/pytorch/base/2"],
        kernel_sources=["alice/train-nb"],
    )
    assert d["status"] == "ok" and d["ok"] and d["findings"] == []
    assert set(paths(d).values()) == {"ok"} and len(d["paths"]) == 5
    assert {s["ref"]: s["paths"] for s in d["sources"]} == {
        "example-comp": 2,
        "alice/features": 1,
        "alice/enc/pytorch/base/2": 1,
        "alice/train-nb": 1,
    }
    model = next(s for s in d["sources"] if s["kind"] == "model")
    assert model["mount"] == "/kaggle/input/models/alice/enc/pytorch/base/2"
    assert model["older_mount"] == "/kaggle/input/enc/pytorch/base/2"


def test_mount_names_follow_kaggle():
    assert preflight.mounts("competition", "example-comp") == [("competitions", "example-comp"), ("example-comp",)]
    assert preflight.mounts("dataset", "alice/data/3") == [("datasets", "alice", "data"), ("data",)]
    assert preflight.mounts("notebook", "alice/nb") == [("notebooks", "alice", "nb"), ("nb",)]
    assert preflight.mounts("model", "Alice/Enc/PyTorch/base/2") == [
        ("models", "alice", "enc", "pytorch", "base", "2"),
        ("enc", "pytorch", "base", "2"),
    ]


def test_joins_pathlib_and_names_assigned_once(tmp_path):
    code = (
        "import os\nfrom pathlib import Path\n"
        'INPUT = "/kaggle/input"\n'
        'DATA = os.path.join(INPUT, "datasets", "alice", "features")\n'
        'MODEL = Path(INPUT) / "models" / "alice" / "enc" / "pytorch" / "base" / "1"\n'
        'a = open(os.path.join(DATA, "f.csv"))\n'
        'b = (MODEL / "config.json").read_text()\n'
        'c = "/".join(["/kaggle/input", "competitions", "example-comp", "test.csv"])\n'
        'd = Path(DATA).joinpath("sub", "g.csv")\n'
    )
    d = check(tmp_path, code, dataset_sources=["alice/features"], model_sources=["alice/enc/pytorch/base/1"])
    got = paths(d)
    assert got["/kaggle/input/datasets/alice/features/f.csv"] == "ok"
    assert got["/kaggle/input/models/alice/enc/pytorch/base/1/config.json"] == "ok"
    assert got["/kaggle/input/competitions/example-comp/test.csv"] == "ok"
    assert got["/kaggle/input/datasets/alice/features/sub/g.csv"] == "ok"
    assert d["status"] == "ok", d["findings"]


def test_f_strings_with_literal_parts(tmp_path):
    code = (
        'fold = 0\nVER = "2"\n'
        'a = f"/kaggle/input/datasets/alice/features/fold{fold}.parquet"\n'  # fold is 0: one value
        'b = f"/kaggle/input/models/alice/enc/pytorch/base/{VER}/model.pt"\n'
        "for i in range(5):\n"
        '    c = f"/kaggle/input/datasets/alice/features/part{i}.csv"\n'  # the file part varies: still checked
        'd = "/kaggle/input/%s/x.csv" % fold\n'
        'e = "/kaggle/input/datasets/alice/{}/y.csv".format(name)\n'  # name is unknown
    )
    d = check(tmp_path, code, dataset_sources=["alice/features"], model_sources=["alice/enc/pytorch/base/2"])
    got = paths(d)
    assert got["/kaggle/input/datasets/alice/features/fold0.parquet"] == "ok"
    assert got["/kaggle/input/models/alice/enc/pytorch/base/2/model.pt"] == "ok"
    assert got["/kaggle/input/datasets/alice/features/part{i}.csv"] == "ok"
    assert got["/kaggle/input/datasets/alice/{name}/y.csv"] == "dynamic"
    assert got["/kaggle/input/0/x.csv"] == "missing"  # % with a known value is a real path
    notes = by_check(d, "dynamic path")
    assert notes and all(n["status"] == "note" for n in notes) and "didn't check" in notes[0]["detail"]


def test_a_path_ck_cant_work_out_is_not_checked_and_never_guessed(tmp_path):
    code = 'import sys\nname = sys.argv[1]\nx = open(f"/kaggle/input/{name}/data.csv")\n'
    d = check(tmp_path, code, competition_sources=[])
    assert paths(d) == {"/kaggle/input/{name}/data.csv": "dynamic"}
    assert d["status"] == "ok" and not by_check(d, "missing input")


def test_missing_model_mount_names_the_version_attached(tmp_path):
    code = 'import torch\nm = torch.load("/kaggle/input/models/alice/enc/pytorch/base/3/model.pt")\n'
    d = check(tmp_path, code, model_sources=["alice/enc/pytorch/base/2"])
    assert d["status"] == "fail" and d["ok"] is False
    (f,) = by_check(d, "missing input")
    assert f["status"] == "fail" and f["where"] == "run.py:2"
    assert "alice/enc/pytorch/base/2, a different version" in f["detail"]
    assert f["fix"] == 'Add "alice/enc/pytorch/base/3" to model_sources in kernel-metadata.json.'
    assert paths(d) == {"/kaggle/input/models/alice/enc/pytorch/base/3/model.pt": "missing"}


def test_paths_that_need_the_same_source_are_one_problem(tmp_path):
    code = 'D = "/kaggle/input/datasets/alice/gone"\na = open(D + "/a.csv")\nb = open(D + "/b.csv")\n'
    d = check(tmp_path, code)
    (f,) = by_check(d, "missing input")
    assert "(and 2 more paths under it)" in f["detail"] and f["fix"].startswith('Add "alice/gone" to dataset_sources')
    assert d["counts"]["fail"] == 1


def test_missing_source_in_the_older_layout(tmp_path):
    d = check(tmp_path, 'x = open("/kaggle/input/my-wheels/peft.whl")\n')
    (f,) = by_check(d, "missing input")
    assert '"my-wheels"' in f["fix"] and "dataset_sources" in f["fix"]


def test_unused_sources_are_warnings_but_not_failures(tmp_path):
    code = (
        'import os\nfor d, _, fs in os.walk("/kaggle/input"):\n    print(d)\n'
        'x = open("/kaggle/input/example-comp/t.csv")\n'
    )
    d = check(tmp_path, code, dataset_sources=["alice/old-folds"])
    (f,) = by_check(d, "unused source")
    assert f["status"] == "warn" and "alice/old-folds" in f["detail"] and f["fix"].startswith("Remove it")
    assert d["status"] == "warn" and d["ok"]  # Kaggle's os.walk starter code doesn't count as reading every source
    assert paths(d)["/kaggle/input"] == "root"


def test_unused_source_is_only_a_note_when_a_path_ck_cant_work_out_may_read_it(tmp_path):
    code = 'import sys\nx = open(f"/kaggle/input/datasets/alice/{sys.argv[1]}/a.csv")\n'
    d = check(tmp_path, code, competition_sources=[], dataset_sources=["alice/features"])
    (f,) = by_check(d, "unused source")
    assert f["status"] == "note" and d["status"] == "ok"


def test_notebook_cells_magics_and_internet_off_with_pip(tmp_path):
    cells = [
        "!pip install peft\n%pip install --no-index --find-links /kaggle/input/wheels peft\n",
        "import os\nCOMP = '/kaggle/input/competitions/example-comp'\n",  # a name from an earlier cell
        "import pandas as pd\ndf = pd.read_csv(os.path.join(COMP, 'test.csv'))\n"
        "!ls /kaggle/input/datasets/alice/extra\n",
        "%%bash\nls /kaggle/input/competitions/example-comp\npip install -q /kaggle/input/wheels/x.whl\n",
        "%%time\nx = open('/kaggle/input/competitions/example-comp/sample_submission.csv')\n",
    ]
    d = preflight.run(folder(tmp_path, notebook=cells, dataset_sources=["alice/wheels"]))
    got = paths(d)
    assert got["/kaggle/input/competitions/example-comp/test.csv"] == "ok"
    assert got["/kaggle/input/competitions/example-comp/sample_submission.csv"] == "ok"
    assert got["/kaggle/input/datasets/alice/extra"] == "missing"
    assert "/kaggle/input/not-code-just-text" not in got  # markdown cells aren't code
    (net,) = by_check(d, "internet")  # only the first pip needs the internet; --no-index and a local .whl don't
    assert (
        net["status"] == "warn" and "pip install peft" in net["detail"] and net["where"] == "infer.ipynb cell 1 line 1"
    )
    (miss,) = by_check(d, "missing input")
    assert miss["where"] == "infer.ipynb cell 4 line 3"


def test_pip_in_subprocess_and_hugging_face_downloads_with_internet_off(tmp_path):
    code = (
        "import subprocess, os\n"
        'subprocess.run(["pip", "install", "-U", "peft"])\n'
        'os.system("pip install -r /kaggle/input/example-comp/requirements.txt")\n'
        "from transformers import AutoModel\n"
        'm = AutoModel.from_pretrained("bert-base-uncased")\n'
        'local = AutoModel.from_pretrained("/kaggle/input/example-comp/bert")\n'
    )
    d = check(tmp_path, code)
    found = {(f["where"], f["status"]) for f in by_check(d, "internet")}
    assert found == {("run.py:2", "warn"), ("run.py:3", "warn"), ("run.py:5", "warn")}
    # the same code with internet on has no internet warnings
    d = check(tmp_path, code, enable_internet=True, competition_sources=[])
    assert not by_check(d, "internet")


def test_internet_not_set_counts_as_on_like_the_kaggle_cli(tmp_path):
    meta = {k: v for k, v in META.items() if k != "enable_internet"}
    (tmp_path / "run.py").write_text("import os\n", encoding="utf-8")
    (tmp_path / "kernel-metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    d = preflight.run(tmp_path)
    assert d["settings"]["internet"] is True and d["settings"]["internet_set"] is False
    (note,) = by_check(d, "internet")
    assert note["status"] == "note" and "kaggle CLI sends true" in note["detail"]


def test_accelerator_settings_that_dont_fit_the_code(tmp_path):
    d = check(tmp_path, "import torch\nx = torch.zeros(3).cuda()\n", competition_sources=[])
    (f,) = by_check(d, "accelerator")
    assert f["status"] == "warn" and f["where"] == "run.py:2" and "enable_gpu" in f["fix"]
    fallback = 'import torch\ndevice = "cuda" if torch.cuda.is_available() else "cpu"\n'
    assert not by_check(check(tmp_path, fallback, competition_sources=[]), "accelerator")
    d = check(tmp_path, "import pandas\n", competition_sources=[], enable_gpu=True, machine_shape="NvidiaTeslaP100")
    checks = {(f["status"], f["detail"].split(".")[0]) for f in by_check(d, "accelerator")}
    assert ("warn", "machine_shape NvidiaTeslaP100 is retired") in checks
    assert any(s == "note" for s, _ in checks)  # GPU on, but nothing in the code uses it


def test_local_modules_the_code_imports_are_read(tmp_path):
    files = {
        "paths.py": 'import os\nBASE = "/kaggle/input/datasets/alice"\nFEATS = os.path.join(BASE, "features")\n',
        "model_io.py": 'def load():\n    return open("/kaggle/input/models/alice/enc/pytorch/base/1/w.bin", "rb")\n',
    }
    code = (
        "import model_io\nfrom paths import FEATS\nimport paths as P\n"
        "x = open(FEATS + '/a.csv')\ny = P.BASE + '/gone/b.csv'\n"
    )
    d = check(
        tmp_path, code, files=files, dataset_sources=["alice/features"], model_sources=["alice/enc/pytorch/base/1"]
    )
    assert set(d["scanned"]) == {"run.py", "paths.py", "model_io.py"}
    got = paths(d)
    assert got["/kaggle/input/datasets/alice/features/a.csv"] == "ok"
    assert got["/kaggle/input/models/alice/enc/pytorch/base/1/w.bin"] == "ok"
    assert got["/kaggle/input/datasets/alice/gone/b.csv"] == "missing"


def test_a_name_assigned_two_values_is_not_guessed(tmp_path):
    code = (
        'D = "/kaggle/input/datasets/alice/a"\nif x:\n    D = "/kaggle/input/datasets/alice/b"\n'
        'f = open(D + "/f.csv")\n'
    )
    d = check(tmp_path, code, dataset_sources=["alice/a", "alice/b"])
    assert "/kaggle/input/datasets/alice/b/f.csv" not in paths(d)  # D isn't one value: its use isn't checked
    assert {s["ref"]: s["paths"] for s in d["sources"]} == {"example-comp": 0, "alice/a": 1, "alice/b": 1}


def test_code_ck_cant_parse_is_read_by_pattern(tmp_path):
    d = check(tmp_path, 'x = open("/kaggle/input/datasets/alice/gone/a.csv"\nprint(((\n')
    assert by_check(d, "missing input") and by_check(d, "code")[0]["status"] == "note"


def test_metadata_fields_the_kaggle_cli_needs(tmp_path):
    d = check(
        tmp_path,
        "",
        language="R",
        kernel_type="notebook",  # but run.py is not a notebook
        model_sources=["alice/enc/pytorch/base"],  # no version
        dataset_sources="alice/data",  # not a list
        enable_gpu="yes",
        title="abc",
    )
    details = " | ".join(f["detail"] for f in by_check(d, "metadata") if f["status"] == "fail")
    for words in ("language", "isn't a .ipynb", "owner/model/framework/variation/version", "should be a list",
                  "only accepts true or false", "at least five"):  # fmt: skip
        assert words in details, words
    assert d["status"] == "fail"


def test_no_code_file_and_broken_json(tmp_path):
    d = check(tmp_path, "", code_file="missing.py")
    assert any("doesn't exist" in f["detail"] for f in by_check(d, "metadata"))
    (tmp_path / "kernel-metadata.json").write_text("{not json", encoding="utf-8")
    d = preflight.run(tmp_path)
    assert d["status"] == "fail" and "isn't valid JSON" in d["findings"][0]["detail"]
    with pytest.raises(UsageError) as e:
        preflight.run(tmp_path / "nowhere")
    assert "kaggle kernels init" in e.value.fix


def test_kagglehub_handles_must_be_attached(tmp_path):
    code = (
        "import kagglehub\n"
        'p = kagglehub.model_download("alice/enc/pyTorch/base")\n'
        'q = kagglehub.dataset_download("alice/other")\n'
    )
    d = check(tmp_path, code, model_sources=["alice/enc/pytorch/base/2"])
    (f,) = by_check(d, "kagglehub")
    assert "alice/other" in f["detail"] and f["where"] == "run.py:3"
    model = next(s for s in d["sources"] if s["kind"] == "model")
    assert model["used"] and model["used_via"] == "kagglehub"


def test_a_utility_script_notebook_is_read_by_import(tmp_path):
    code = "import os\nfrom my_helpers import load\nimport other_tools\n"
    d = check(tmp_path, code, competition_sources=[], kernel_sources=["alice/my-helpers", "alice/unused-nb"])
    used = {s["ref"]: s["used_via"] for s in d["sources"]}
    assert used == {"alice/my-helpers": "import", "alice/unused-nb": None}
    (f,) = by_check(d, "unused source")
    assert "alice/unused-nb" in f["detail"]


def test_gpu_use_in_a_shell_line(tmp_path):
    d = preflight.run(folder(tmp_path, notebook=["import os\n", "!nvidia-smi\n"], competition_sources=[]))
    (f,) = by_check(d, "accelerator")
    assert f["where"] == "infer.ipynb cell 3 line 1"


# -- --remote, with the fake Kaggle ---------------------------------------------------------------------------
REMOTE_CODE = (
    'import pandas as pd\nt = pd.read_csv("/kaggle/input/competitions/example-comp/test.csv")\n'
    'w = open("/kaggle/input/models/alice/enc/pytorch/base/2/weights/model.bin")\n'
    'g = open("/kaggle/input/models/alice/enc/pytorch/base/2/tokenizer.json")\n'
    'for i in range(5):\n    f = open(f"/kaggle/input/datasets/alice/features/fold{i}.parquet")\n'
)


def remote_fake():
    fake = FakeAdapter()
    fake.inputs[("competition", "example-comp")] = InputFiles("ok", ["train.csv", "test.csv"])
    fake.inputs[("model", "alice/enc/pytorch/base/2")] = InputFiles("ok", ["weights/model.bin", "config.json"])
    fake.inputs[("dataset", "alice/features")] = InputFiles("ok", ["fold0.parquet", "fold1.parquet"])
    return fake


def test_remote_confirms_sources_and_the_exact_files(tmp_path):
    f = folder(tmp_path, REMOTE_CODE, dataset_sources=["alice/features"], model_sources=["alice/enc/pytorch/base/2"])
    fake = remote_fake()
    d = preflight.run(f, fake, remote=True)
    assert d["remote"]["asked"] and {s["remote"] for s in d["sources"]} == {"ok"}
    (gone,) = by_check(d, "remote file")
    assert gone["status"] == "fail" and "tokenizer.json isn't in model alice/enc/pytorch/base/2" in gone["detail"]
    assert d["status"] == "fail"
    status = {p["path"]: p.get("remote") for p in d["paths"]}
    assert status["/kaggle/input/models/alice/enc/pytorch/base/2/weights/model.bin"] == "ok"
    assert status["/kaggle/input/datasets/alice/features/fold{i}.parquet"] == "ok"  # a pattern: fold*.parquet
    assert fake.calls.count("input_files") == 3 and fake.sent == []


def test_remote_missing_and_forbidden_sources(tmp_path):
    f = folder(tmp_path, REMOTE_CODE, dataset_sources=["alice/features"], model_sources=["alice/enc/pytorch/base/2"])
    fake = remote_fake()
    fake.inputs[("competition", "example-comp")] = InputFiles("forbidden")
    del fake.inputs[("dataset", "alice/features")]
    d = preflight.run(f, fake, remote=True)
    found = {f["detail"]: f for f in by_check(d, "remote source")}
    assert "You may not read competition example-comp." in found
    assert "/rules" in found["You may not read competition example-comp."]["fix"]
    assert "Kaggle has no dataset alice/features, or you can't see it." in found


def test_remote_without_a_login_still_runs_the_local_checks(tmp_path):
    f = folder(tmp_path, REMOTE_CODE, dataset_sources=["alice/features"], model_sources=["alice/enc/pytorch/base/2"])
    fake = remote_fake()

    def no_login(kind, ref):
        raise AuthError("No Kaggle login found.", "Run: kaggle auth login.", id="auth.missing")

    fake.input_files = no_login
    d = preflight.run(f, fake, remote=True)
    assert d["remote"]["asked"] is False and d["remote"]["fix"] == "Run: kaggle auth login."
    (w,) = by_check(d, "remote")
    assert w["status"] == "warn" and d["status"] == "warn" and d["ok"]  # local checks passed; remote skipped


def test_kaggle_adapter_maps_404_and_403_for_sources(monkeypatch):
    """The real adapter, with its Kaggle calls replaced: nothing reaches the network."""
    a = KaggleAdapter(min_interval=0)

    def refuse(status):
        def call(fn):
            if status == 403:
                err = AuthError("forbidden", "join", id="auth.forbidden")
                err.status = 403
                raise err
            raise ApiError("not found", "", True, status, id="api.not_found")

        return call

    monkeypatch.setattr(a, "_sdk", refuse(404))
    assert a.input_files("dataset", "alice/gone").status == "missing"
    monkeypatch.setattr(a, "_sdk", refuse(403))
    assert a.input_files("dataset", "alice/private").status == "forbidden"
    monkeypatch.setattr(a, "data_files", lambda slug: ["test.csv"])
    assert a.input_files("competition", "example-comp").files == ["test.csv"]

    class Page:
        def __init__(self, names, token):
            self.dataset_files = [type("F", (), {"name": n}) for n in names]
            self.error_message, self.next_page_token = None, token

    pages = iter([Page(["a.csv"], "t2"), Page(["sub/b.csv"], "")])
    monkeypatch.setattr(a, "_sdk", lambda fn: next(pages))
    assert a.input_files("dataset", "alice/data/3").files == ["a.csv", "sub/b.csv"]


# -- the command and the agent tool -----------------------------------------------------------------------------
def test_cli_exit_codes_json_and_strict(tmp_path, capsys, monkeypatch):
    (tmp_path / "bad").mkdir()
    bad = folder(tmp_path / "bad", 'x = open("/kaggle/input/nope/a")\n')
    assert main(["preflight", str(bad)]) == 2
    out = capsys.readouterr().out
    assert "FAIL  missing input (run.py:1)" in out and "fix:" in out

    (tmp_path / "warn").mkdir()
    warn = folder(tmp_path / "warn", 'x = open("/kaggle/input/example-comp/a.csv")\n', dataset_sources=["alice/x"])
    assert main(["--json", "preflight", str(warn)]) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["schema"] == "ck/1" and d["command"] == "preflight" and d["ok"] and d["status"] == "warn"
    assert main(["preflight", str(warn), "--strict"]) == 2
    capsys.readouterr()

    monkeypatch.chdir(warn)  # default folder: the current one, and no ck.toml needed anywhere
    assert main(["preflight", "--json"]) == 0
    capsys.readouterr()
    assert main(["preflight", str(tmp_path / "nowhere")]) == 2
    assert "kernel-metadata.json" in capsys.readouterr().err


def test_cli_remote_uses_the_adapter_and_is_read_only(tmp_path, capsys):
    f = folder(tmp_path, REMOTE_CODE, dataset_sources=["alice/features"], model_sources=["alice/enc/pytorch/base/2"])
    fake = remote_fake()
    assert main(["preflight", str(f), "--remote"], adapter=fake) == 2  # tokenizer.json isn't in the model
    out = capsys.readouterr().out
    assert "[ok]" in out and "remote file" in out and fake.sent == []
    assert main(["preflight", str(f)], adapter=fake) == 0  # without --remote Kaggle isn't asked
    assert fake.calls.count("input_files") == 3


def test_demo_folder_never_asks_kaggle(tmp_path, capsys):
    assert main(["--dir", str(tmp_path), "init", "--demo", "--no-agents"]) == 0
    (tmp_path / "nb").mkdir()
    f = folder(tmp_path / "nb", 'x = open("/kaggle/input/example-comp/a.csv")\n')
    capsys.readouterr()
    assert main(["--dir", str(tmp_path), "--json", "preflight", str(f), "--remote"]) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["remote"]["asked"] is False and "demo" in d["remote"]["skipped"]


def test_mcp_tool_checks_folders_inside_the_project_only(env, tmp_path_factory):
    from compkeeper.mcp_server import build_tools

    (env.root / "infer").mkdir()
    folder(env.root / "infer", 'x = open("/kaggle/input/models/alice/enc/pytorch/base/3/m.pt")\n')
    tool = build_tools(env.root, env.fake)["check_notebook_inputs"]
    d = tool(folder="infer")
    assert d["ok"] is False and d["status"] == "fail" and by_check(d, "missing input")
    away = tmp_path_factory.mktemp("away")
    folder(away, "")
    out = tool(folder=str(away))
    assert out["ok"] is False and "outside the project folder" in out["error"]["message"]
    assert tool(folder="nowhere")["error"]["fix"]
