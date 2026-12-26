"""只用自造小文件，不含真实权重。从仓库根目录运行：python -B -m unittest packages.B.PW.test_check_weights"""
import contextlib
import copy
import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from packages.A.GPU import weights
from packages.B.PE import env_fingerprint as pe
from packages.B.PW import check_weights as pw

BASE = "stable-diffusion-xl-base-1.0"
CANNY, DEPTH = "controlnet-canny-sdxl-1.0", "controlnet-depth-sdxl-1.0"
NAME = "diffusion_pytorch_model.fp16.safetensors"
UNET, VOCAB = f"{BASE}/unet/{NAME}", f"{BASE}/tokenizer/vocab.json"


def fake():
    """与真实清单同样的 26 个路径，内容换成自造短文本。"""
    rows, data = [], {}
    for row in weights.files():
        body = f"FAKE {row['repo']}/{row['path']}\n".encode()
        rows.append(dict(row, bytes=len(body), blob=hashlib.sha1(b"blob %d\0" % len(body) + body).hexdigest(),
                         sha256=hashlib.sha256(body).hexdigest() if row["sha256"] else ""))
        data[f"{row['repo'].split('/')[1]}/{row['path']}"] = body
    return rows, data


def windows_facts():
    """按期望值虚构的 PE 事实，只用来测规则，不是运行证据。"""
    pins, want = pe.load_pins(), pe.PROFILES["windows-gpu"]
    name = want["gpu_name"]
    return {
        "stable": {
            "location": "windows-gpu", "os": {"system": "Windows", "machine": "AMD64"},
            "python": {"version": want["python"]}, "packages": {**pins["lock"], **pins["torch"]},
            "gpu": [{"name": name, "driver": "0.0", "total_mib": want["gpu_total_mib"]}],
            "torch": {"version": want["torch"], "cuda": want["torch_cuda"]}, "sysmem_policy": "unknown",
            "pins": {item: pe.text_sha256(pe.HERE / item) for item in pe.PIN_FILES}},
        "observed": {
            "isolation": {"venv": True, "system_site": False, "user_site": False, "pythonpath_set": False},
            "dependency_conflicts": [], "gpu_status": "ok", "gpu_idle": [{"utilization_pct": 0} for _ in range(5)],
            "probe": {"status": "ok", "import_error": None, "group_offload_api": True, "network_attempts": 0,
                      "cuda": {"error": None, "name": name, "roundtrip": True, "fp16_matmul": True}}}}


class Case(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.top = Path(holder.name).resolve()
        self.folder = self.top / "models"
        self.rows, data = fake()
        for name, body in data.items():
            (self.folder / name).parent.mkdir(parents=True, exist_ok=True)
            (self.folder / name).write_bytes(body)
        patch = mock.patch.object(weights, "files", return_value=self.rows)
        patch.start()
        self.addCleanup(patch.stop)
        self.pe = self.top / "pe.json"
        self.pe.write_text(json.dumps(pe.build_receipt(windows_facts(), "windows-gpu")), encoding="utf-8")

    def bad(self):
        receipt = pw.build_receipt(self.folder, "env:x")
        self.assertEqual(pw.verify(receipt), [])
        found = {f"{f['repo'].split('/')[1]}/{f['path']}": f["status"] for f in receipt["files"] if f["status"] != "ok"}
        self.assertEqual(receipt["conclusion"], "fail" if found or receipt["facts"]["unexpected_count"] else "pass")
        return found, receipt["facts"]["unexpected_count"]

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = pw.main([str(a) for a in args])
        return code, out.getvalue(), err.getvalue()

    def link(self, path, to):
        try:
            os.symlink(to, path, target_is_directory=to.is_dir())
        except OSError:
            self.skipTest("本机不允许创建链接")


class Files(Case):
    def test_complete_folder_passes(self):
        self.assertEqual(self.bad(), ({}, 0))

    def test_agrees_with_weights_digest(self):
        for row in self.rows:
            path = weights.target(self.folder, row)
            fact = pw.inspect(self.folder, row)
            self.assertEqual((pw.judge(row, fact), fact["sha256"]), ("ok", weights.digest(path, row)))

    def test_every_problem_is_named_in_one_run(self):
        for name in (UNET, VOCAB):
            path = self.folder / name
            path.write_bytes(path.read_bytes()[:-1] + b"!")
        (self.folder / CANNY / "config.json").unlink()
        short = self.folder / DEPTH / NAME
        short.write_bytes(short.read_bytes()[:-1])
        self.assertEqual(self.bad(), ({UNET: "digest", VOCAB: "digest", f"{CANNY}/config.json": "missing",
                                       f"{DEPTH}/{NAME}": "length"}, 0))

    def test_swapped_controlnets(self):
        one, two = self.folder / CANNY / NAME, self.folder / DEPTH / NAME
        first, second = one.read_bytes(), two.read_bytes()
        one.write_bytes(second)
        two.write_bytes(first)
        self.assertEqual(self.bad(), ({f"{CANNY}/{NAME}": "digest", f"{DEPTH}/{NAME}": "digest"}, 0))

    def test_unexpected_files_fail(self):
        for name in ("unet/diffusion_pytorch_model.bin", "unet/x.safetensors.partial", "modeling.py"):
            (self.folder / BASE / name).write_bytes(b"x")
        self.assertEqual(self.bad(), ({}, 3))

    def test_linked_file_and_folder(self):
        moved = self.top / "blob"
        (self.folder / UNET).rename(moved)
        self.link(self.folder / UNET, moved)
        (self.folder / CANNY).rename(self.top / "elsewhere")
        self.link(self.folder / CANNY, self.top / "elsewhere")
        found, extra = self.bad()
        self.assertEqual(found, {UNET: "link", **{f"{CANNY}/{n}": "link" for n in ("README.md", "config.json", NAME)}})
        self.assertEqual(extra, 1)

    def test_link_between_repositories_inside_the_folder(self):
        (self.folder / CANNY).rename(self.folder / "other")
        self.link(self.folder / CANNY, self.folder / "other")
        self.assertEqual({v for v in self.bad()[0].values()}, {"link"})

    def test_link_loop(self):
        path = self.folder / UNET
        path.unlink()
        self.link(path, path)
        self.assertEqual(self.bad(), ({UNET: "link"}, 0))

    def test_read_error_is_not_a_pass(self):
        with mock.patch.object(pw, "measure", side_effect=PermissionError("C:/secret")):
            receipt = pw.build_receipt(self.folder, "env:x")
        self.assertEqual({f["status"] for f in receipt["files"]}, {"unreadable"})
        self.assertNotIn("secret", json.dumps(receipt))


class Receipts(Case):
    def test_tampering_is_found(self):
        good = pw.build_receipt(self.folder, "env:x")
        self.assertEqual(pw.verify(good, "env:x"), [])
        self.assertEqual(pw.verify(good, "env:y"), ["环境编号与 PE 回执不同"])
        for change in (lambda r: r["facts"]["files"][5].update(sha256="0" * 64),
                       lambda r: r["facts"]["files"][0].update(git_blob=None),
                       lambda r: r["files"][3].update(status="missing"),
                       lambda r: r["facts"].update(unexpected_count=1),
                       lambda r: r["facts"]["files"].pop(),
                       lambda r: r["sources"].update({pw.SOURCES[0]: "0"}),
                       lambda r: r["sources"].popitem(),
                       lambda r: r.update(conclusion="fail"),
                       lambda r: r.update(receipt_version="pw-receipt 9"),
                       lambda r: r.pop("facts")):
            broken = copy.deepcopy(good)
            change(broken)
            self.assertTrue(pw.verify(broken))
        for junk in (None, [], {}, "x"):
            self.assertTrue(pw.verify(junk))

    def test_command_line(self):
        out = self.top / "out" / "pw.json"
        code, shown, _ = self.run_cli("collect", "--folder", self.folder, "--pe", self.pe, "--out", out)
        self.assertEqual(code, 0)
        self.assertIn("26 件通过，0 件不符，多余 0 件", shown)
        self.assertNotIn(str(self.top), out.read_text(encoding="utf-8"))
        self.assertEqual(self.run_cli("verify", out, "--pe", self.pe)[0], 0)
        self.assertEqual(self.run_cli("collect", "--folder", self.folder, "--pe", self.pe, "--out", out)[0], 2)

        (self.folder / UNET).write_bytes(b"x")
        (self.folder / "private-name.txt").write_bytes(b"x")
        second = self.top / "out" / "pw-2.json"
        code, shown, _ = self.run_cli("collect", "--folder", self.folder, "--pe", self.pe, "--out", second)
        self.assertEqual(code, 1)
        self.assertIn(f"大小不同  {UNET}", shown)
        self.assertIn("private-name", shown)
        self.assertNotIn("private-name", second.read_text(encoding="utf-8"))
        self.assertEqual(self.run_cli("verify", second)[0], 1)

    def test_refused_before_reading_weights(self):
        facts = windows_facts()
        facts["observed"]["gpu_idle"][0]["utilization_pct"] = 50
        busy = self.top / "busy.json"
        busy.write_text(json.dumps(pe.build_receipt(facts, "windows-gpu")), encoding="utf-8")
        repo = self.top / "repo"
        (repo / ".git").mkdir(parents=True)
        out = self.top / "pw.json"
        with mock.patch.object(pw, "measure", side_effect=AssertionError("不应读取")):
            for folder, proof, target in ((self.folder, busy, out), (self.folder, self.pe, self.folder / "r.json"),
                                          (self.folder, self.pe, repo / "r.json"), (self.top / "none", self.pe, out)):
                self.assertEqual(self.run_cli("collect", "--folder", folder, "--pe", proof, "--out", target)[0], 2)
        self.assertFalse(out.exists())

    def test_no_network_code(self):
        text = Path(pw.__file__).read_text(encoding="utf-8")
        for word in ("urllib", "socket", "requests", "weights.fetch", "weights.remote"):
            self.assertNotIn(word, text)


class RealManifest(unittest.TestCase):
    def test_26_files(self):
        rows = weights.files()
        self.assertEqual((len(rows), sum(bool(r["sha256"]) for r in rows)), (26, 6))


if __name__ == "__main__":
    unittest.main()
