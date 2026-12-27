"""仅合成配对夹具，模拟已归档回执的字段，不接触宿主、模型或 GPU。"""
import json
import shutil

import numpy as np
from PIL import Image
import pytest

from packages.A.GPU import analysis as qa, restore_check, weights
from packages.A.GPU.test_gpu import synthetic
from packages.A.R17c.paired import _digest, reopen


def write(path, obj):
    path.write_bytes(json.dumps(obj, indent=2).encode())


def seal(root):
    record = root.parent / "manifest.json"
    write(record, restore_check.manifest(root))
    return root, record, qa.sha(record.read_bytes()), "paired"


@pytest.fixture(scope="module")
def exported(tmp_path_factory):
    return build(tmp_path_factory.mktemp("paired") / "restore")


def build(root):
    src = root / "inputs"
    src.mkdir(parents=True)
    target = root / "outputs" / "paired"
    target.mkdir(parents=True)
    rgb = np.full((512, 512, 3), 255, np.uint8)
    rgb[100:300, 150:300] = 0
    edge = np.zeros(rgb.shape[:2], np.uint8)
    edge[64:448] = qa.edges(rgb[64:448])
    depth = edge.copy()
    depth[150, 180] = 99
    mask = (depth > 0).astype(np.uint8) * 255
    meta = dict(sample="AF-H02", scope="technical-only", resolution=512,
                use_until="2099-01-01T00:00:00+00:00", depth_source="same-camera CPU projection, axial mm",
                near=10, far=20, canny=[100, 200], valid_pixels=int((mask > 0).sum()), files={})
    y, x = map(int, np.argwhere(edge > 0)[0])
    meta.update(depth_map="inverse near-white, invalid black",
                depth_pins=[[y, x, 255, 10], [150, 180, 99, 1 / (99 / 255 * .05 + .05)]])
    for name, pixels in zip(qa.NAMES, (rgb, edge, depth, mask)):
        path = src / (name + ".png")
        Image.fromarray(pixels).save(path)
        meta["files"][name] = qa.sha(path.read_bytes())
    write(src / "input.json", meta)
    models = [dict(m, sha256=m["sha256"] or qa.sha(b"fixture")) for m in weights.files()]
    scripts = {"test": qa.sha(b"test")}
    common = dict(phase="paired", environment="fixture", config=qa.CONFIG_SHA, weights=_digest(models),
                  script=_digest(scripts), inputs=qa.sha((src / "input.json").read_bytes()))
    for name, value in dict(models=models, scripts=scripts, input=meta, run=common,
                            settings=qa.config(qa.HERE / "technical.json")).items():
        write(target / (name + ".json"), value)
    with (target / "attempts.jsonl").open("wb") as log:
        for row in synthetic():
            arm = row["arm"]
            path = target / (arm + "-" + row["run"] + ".png")
            image = Image.new("RGB", (512, 512), (ord(arm), 0, 0))
            image.putpixel((100, 100), (255, 255, 255))
            image.save(path)
            row.update(common, output=qa.sha(path.read_bytes()), arm_name=qa.LABELS[arm])
            log.write(json.dumps(row).encode() + b"\n")
    qa.export(target, dict(input=rgb, canny=edge, depth=depth, mask=mask))
    return root


@pytest.fixture
def archive(tmp_path, exported):
    root = shutil.copytree(exported, tmp_path / "restore")
    return root, root / "outputs" / "paired"


def test_different_versions_for_same_pixels(archive):
    root, folder = archive
    args = seal(root)
    before = restore_check.manifest(root)
    rows = reopen(*args)
    assert len({r["version"] for r in rows}) == 6
    assert len({r["output_sha256"] for r in rows}) == 3
    for row in rows:
        item = reopen(*args, row["version"])
        assert item["prompt_version"] == qa.CONFIG_SHA and item["settings"]["seed"] == 42
        assert item["models"][0]["revision"] == weights.files()[0]["revision"]
        assert set(item["images"]) == set(qa.NAMES)
        assert item["request"]["run"] == row["repeat"]
        assert item["output"] == (folder / (row["arm"] + "-" + row["repeat"] + ".png")).read_bytes()
    assert restore_check.manifest(root) == before
    for key in ("", "0" * 64, rows[0]["version"][:12], "../paired"):
        with pytest.raises(ValueError):
            reopen(*args, key)
    with pytest.raises(ValueError):
        reopen(*args[:2], "0" * 64, "paired")
    with pytest.raises(ValueError):
        reopen(*args[:3], "../paired")


def test_other_arm_and_input_required(archive):
    root, folder = archive
    args = seal(root)
    key = reopen(*args)[0]["version"]
    path = folder / "D-warm.png"
    raw = path.read_bytes()
    path.write_bytes((folder / "N-cold.png").read_bytes())
    with pytest.raises(ValueError, match="file digest"):
        reopen(*args, key)
    path.write_bytes(raw)
    (root / "inputs" / "mask.png").unlink()
    with pytest.raises(ValueError, match="missing file"):
        reopen(*args, key)


@pytest.mark.parametrize("field", ["settings", "models", "scripts", "input", "run"])
def test_cross_reference_under_new_pin(archive, field):
    root, folder = archive
    path = folder / (field + ".json")
    obj = json.loads(path.read_bytes())
    if field == "models":
        obj[0]["revision"] = "changed"
    else:
        obj["extra"] = 1
    write(path, obj)
    with pytest.raises(ValueError):
        reopen(*seal(root))


@pytest.mark.parametrize("field,value", [("synthetic", True), ("status", "failed"), ("phase", "smoke"),
                                         ("arm_name", "depth"), ("output", "0" * 64)])
def test_reject_mixed_attempt(archive, field, value):
    root, folder = archive
    path = folder / "attempts.jsonl"
    lines = path.read_bytes().splitlines()
    lines[0] = json.dumps(dict(json.loads(lines[0]), **{field: value})).encode()
    path.write_bytes(b"\n".join(lines))
    with pytest.raises(ValueError):
        reopen(*seal(root))


def test_expiry_blocks_before_images(archive):
    root, _ = archive
    path = root / "inputs" / "input.json"
    write(path, dict(json.loads(path.read_bytes()), use_until="2000-01-01T00:00:00+00:00"))
    with pytest.raises(ValueError, match="expired"):
        reopen(*seal(root))


def test_cli_rejects_unknown_without_detail(archive, monkeypatch, capsys):
    from packages.A.R17c.paired import main
    root, _ = archive
    argv = ["paired", *map(str, seal(root))]
    monkeypatch.setattr("sys.argv", argv)
    main()
    first = json.loads(capsys.readouterr().out)[0]
    monkeypatch.setattr("sys.argv", [*argv, first["version"]])
    main()
    assert json.loads(capsys.readouterr().out) == dict(first, prompt_version=qa.CONFIG_SHA)
    monkeypatch.setattr("sys.argv", [*argv, "0" * 64])
    with pytest.raises(SystemExit) as exc:
        main()
    logs = capsys.readouterr()
    assert exc.value.code == 2 and not logs.out and str(root) not in logs.err


def test_reject_changed_model_with_updated_references(archive):
    root, folder = archive
    path = folder / "models.json"
    changed = json.loads(path.read_bytes())
    changed[0]["revision"] = "0" * 40
    write(path, changed)
    run = folder / "run.json"
    write(run, dict(json.loads(run.read_bytes()), weights=_digest(changed)))
    log = folder / "attempts.jsonl"
    rows = [dict(json.loads(line), weights=_digest(changed)) for line in log.read_bytes().splitlines()]
    log.write_bytes(b"\n".join(json.dumps(r).encode() for r in rows))
    with pytest.raises(ValueError, match="model revision"):
        reopen(*seal(root))


@pytest.mark.parametrize("case", ["failure", "missing", "tail", "mismatch", "damaged", "solid"])
def test_incomplete_exports_even_with_fresh_pin(archive, case):
    root, folder = archive
    metrics = folder / "metrics.json"
    log = folder / "attempts.jsonl"
    if case == "failure":
        write(folder / "failure.json", {"stage": "export"})
    elif case == "missing":
        metrics.unlink()
    elif case == "tail":
        log.write_bytes(log.read_bytes().rstrip(b"\n"))
    elif case == "mismatch":
        report = json.loads(metrics.read_bytes())
        report["records"][0]["output"] = "0" * 64
        write(metrics, report)
    elif case == "damaged":
        counts = folder / "counts.json"
        write(counts, dict(json.loads(counts.read_bytes()), damaged_tail=True))
    else:
        dest = folder / "D-warm.png"
        Image.new("RGB", (512, 512), (100, 100, 100)).save(dest)
        old = json.loads(log.read_bytes().splitlines()[-1])["output"].encode()
        for path in (metrics, log):
            left, _, right = path.read_bytes().rpartition(old)
            path.write_bytes(left + qa.sha(dest.read_bytes()).encode() + right)
    with pytest.raises(ValueError):
        reopen(*seal(root))
