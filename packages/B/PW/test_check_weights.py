"""只用自造小文件，不含真实权重。从仓库根目录运行：python -B -m unittest packages.B.PW.test_check_weights"""
import contextlib
import copy
import hashlib
import io
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from packages.A.GPU import weights
from packages.B.PE import env_fingerprint as pe
from packages.B.PW import check_weights as pw

BASE = "stable-diffusion-xl-base-1.0"
CANNY, DEPTH = "controlnet-canny-sdxl-1.0", "controlnet-depth-sdxl-1.0"
NAME = "diffusion_pytorch_model.fp16.safetensors"
ENV = "env:" + "a" * 64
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
        receipt = pw.build_receipt(self.folder, ENV)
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
            receipt = pw.build_receipt(self.folder, ENV)
        self.assertEqual({f["status"] for f in receipt["files"]}, {"unreadable"})
        self.assertNotIn("secret", json.dumps(receipt))


class Root(Case):
    """权重目录本身或上级被换成链接、目录联接时，不读取任何文件就拒绝。"""

    def refused(self, folder, text):
        out = self.top / "out" / "root.json"
        with mock.patch.object(pw, "measure", side_effect=AssertionError("不应读取")):
            with self.assertRaisesRegex(ValueError, text):
                pw.build_receipt(folder, ENV)
            code, _, shown = self.run_cli("collect", "--folder", folder, "--pe", self.pe, "--out", out)
        self.assertEqual(code, 2)
        self.assertRegex(shown, text)
        self.assertNotIn(str(self.top), shown)
        self.assertFalse(out.exists())

    def replace_with(self, make):
        """分别替换权重目录、上级目录，以及用 .. 绕过链接的写法。"""
        real = self.top / "real"
        real.mkdir()
        self.folder.rename(real / "models")
        make(self.top / "root", real / "models")
        make(self.top / "parent", real)
        self.refused(self.top / "root", "权重目录是链接")
        self.refused(self.top / "parent" / "models", "权重目录的上级是链接")
        self.refused(self.top / "root" / ".." / "models", "权重目录的上级是链接")
        self.folder = real / "models"
        self.assertEqual(self.bad(), ({}, 0))

    def test_symlink(self):
        self.replace_with(self.link)

    @unittest.skipUnless(os.name == "nt", "目录联接只在 Windows 上有")
    def test_real_junction(self):
        import _winapi  # 创建目录联接不需要管理员权限
        self.replace_with(lambda path, to: _winapi.CreateJunction(str(to), str(path)))

    def test_reparse_attribute(self):
        """在任何系统上模拟 3.11 看到的目录联接：lstat 报普通目录，只有属性带重解析点标记。"""
        original = os.lstat
        for place, text in ((self.folder, "权重目录是链接"), (self.top, "权重目录的上级是链接")):
            def lstat(path, *args, place=place, **kwargs):
                info = original(path, *args, **kwargs)
                if Path(path) != place:
                    return info
                return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=stat.FILE_ATTRIBUTE_DIRECTORY
                                       | stat.FILE_ATTRIBUTE_REPARSE_POINT)

            with self.subTest(text), mock.patch.object(pw, "os", SimpleNamespace(lstat=lstat, walk=os.walk)):
                self.refused(self.folder, text)

    def test_relative_path_under_a_link(self):
        self.link(self.top / "root", self.folder)
        before = os.getcwd()
        self.addCleanup(os.chdir, before)
        os.chdir(self.top)
        self.refused(Path("root"), "权重目录是链接")
        self.assertEqual(pw.build_receipt(Path("models"), ENV)["conclusion"], "pass")

    def test_file_is_not_a_folder(self):
        self.refused(self.pe, "须为真实目录")


class Receipts(Case):
    def test_tampering_is_found(self):
        good = pw.build_receipt(self.folder, ENV)
        self.assertEqual(pw.verify(good, ENV), [])
        self.assertEqual(pw.verify(good, "env:" + "b" * 64), ["环境编号与 PE 回执不同"])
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

    def rejected(self, good, cases):
        for name, change in cases.items():
            with self.subTest(name):
                broken = copy.deepcopy(good)
                change(broken)
                self.assertTrue(pw.verify(broken))
                path = self.top / "broken.json"
                path.write_text(json.dumps(broken), encoding="utf-8")
                self.assertEqual(self.run_cli("verify", path)[0], 1)

    def test_every_field_is_required_and_no_other_is_allowed(self):
        good = pw.build_receipt(self.folder, ENV)
        places = {"回执": lambda r: r, "facts": lambda r: r["facts"], "files": lambda r: r["files"][5],
                  "小文件事实": lambda r: r["facts"]["files"][0], "权重事实": lambda r: r["facts"]["files"][5],
                  "来源": lambda r: r["sources"]}
        cases = {}
        for label, place in places.items():
            for key in place(good):
                cases[f"{label} 缺 {key}"] = lambda r, place=place, key=key: place(r).pop(key)
                cases[f"{label} 的 {key} 为空"] = lambda r, place=place, key=key: place(r).update({key: None})
            cases[f"{label} 多出字段"] = lambda r, place=place: place(r).update(note="x")
        del cases["权重事实 的 git_blob 为空"]  # 权重本来就没有这一项
        self.rejected(good, cases)

    def test_field_formats(self):
        good = pw.build_receipt(self.folder, ENV)
        cases = {}

        def add(place, key, values):
            for value in values:
                cases[f"{key}={value!r:.40}"] = lambda r, value=value: place(r).update({key: value})

        numbers = (-1, True, False, 1.0, "1", [], float("nan"))
        add(lambda r: r["facts"], "free_mib", numbers)
        add(lambda r: r["facts"], "unexpected_count", numbers)
        add(lambda r: r["facts"]["files"][0], "bytes", numbers)
        add(lambda r: r, "created_at", ("", "2026-12-26", "2026-12-26T19:33:26", "2026-12-26T19:33:26+08:00",
                                        "2026-13-01T00:00:00Z", "2026-02-30T00:00:00Z", "2026-12-26T24:00:00Z",
                                        "2026-12-26T19:33:26Z\n", "２０２６-12-26T19:33:26Z", 1, []))
        digests = ("", "a" * 63, "a" * 65, "A" * 64, "g" * 64, "a" * 64 + "\n", 1, ["a" * 64])
        add(lambda r: r["facts"]["files"][0], "sha256", digests)
        add(lambda r: r["facts"]["files"][5], "sha256", digests)
        add(lambda r: r["facts"]["files"][0], "git_blob", ("", "a" * 39, "A" * 40, 1))
        add(lambda r: r["facts"]["files"][5], "git_blob", ("a" * 40, ""))
        add(lambda r: r["sources"], pw.SOURCES[0], digests)
        add(lambda r: r, "env_ref", ("", "a" * 64, "env:x", "env:" + "A" * 64, 1))
        add(lambda r: r, "conclusion", ("PASS", True, ["pass"]))
        add(lambda r: r["files"][0], "status", ("OK", True, ["ok"]))
        add(lambda r: r["facts"]["files"][0], "state", ("ok", "digest", True, ["read"]))
        for key in ("files", "facts", "sources"):
            add(lambda r: r, key, ([], {}, "x", 1))
        add(lambda r: r["facts"], "files", ({}, "x", [None] * 26))
        self.rejected(good, cases)

    def test_unread_file_cannot_carry_results(self):
        (self.folder / UNET).unlink()
        good = pw.build_receipt(self.folder, ENV)
        place = next(i for i, f in enumerate(good["files"]) if f["status"] == "missing")
        self.rejected(good, {key: lambda r, key=key, value=value: r["facts"]["files"][place].update({key: value})
                             for key, value in (("bytes", 1), ("sha256", "a" * 64), ("git_blob", "a" * 40))})

    def test_failed_receipts_still_recompute(self):
        (self.folder / UNET).unlink()                                      # 缺件
        (self.folder / VOCAB).write_bytes(b"")                             # 空文件，字节数为 0
        config = self.folder / CANNY / "config.json"
        config.write_bytes(config.read_bytes()[:-1] + b"!")                # 摘要不同
        (self.folder / "left.partial").write_bytes(b"x")                   # 多余
        original = pw.measure

        def flaky(path, with_blob):
            if path.parent.name == DEPTH and path.name == NAME:
                raise PermissionError
            return original(path, with_blob)

        out = self.top / "failed.json"
        with mock.patch.object(pw, "measure", flaky):
            code = self.run_cli("collect", "--folder", self.folder, "--pe", self.pe, "--out", out)[0]
        self.assertEqual(code, 1)
        receipt = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(sorted(f["status"] for f in receipt["files"] if f["status"] != "ok"),
                         ["digest", "length", "missing", "unreadable"])
        self.assertEqual(pw.verify(receipt), [])
        code, shown, _ = self.run_cli("verify", out, "--pe", self.pe)
        self.assertEqual((code, shown.strip()), (1, "复算一致，结论 fail"))

    def test_unreadable_json_is_refused(self):
        text = json.dumps(pw.build_receipt(self.folder, ENV))
        path = self.top / "bad.json"
        for body in (b"", b"{", b"\xff\xfe", text[:-1].encode(), b"[" * 200000,
                     text.replace('"conclusion"', '"conclusion": "fail", "conclusion"', 1).encode()):
            path.write_bytes(body)
            code, _, shown = self.run_cli("verify", path)
            self.assertEqual(code, 2)
            self.assertNotIn(str(self.top), shown)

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
