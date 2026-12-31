"""只使用十个自造候选与临时下载目录，不接收实际样本或校对文件。"""
import subprocess
import tempfile
from pathlib import Path

from packages.A.R03c.__main__ import read_json
from packages.A.R03c.review import page, resume_page, review
from packages.A.R03c.test_review import example


def check():
    raw, layer, _ = example()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (root / "adjusted.html").open("x", encoding="utf-8", newline="\n") as out:
            out.write(page(raw, layer, single_view=True))
        script = Path(__file__).with_name("export_check.mjs")
        subprocess.run(["node", str(script), str(root)], check=True, timeout=90)
        for width in (1280, 390, 320):
            draft = read_json(root / f"{width}-draft.json")
            final = read_json(root / f"{width}-save.json")
            assert draft["events"] == final["events"][:2] and len(final["events"]) == 10
            assert draft["events"][0]["reason"] == "𠮷" * 239 + "尾"
            assert draft["events"][1]["reason"] == "  边界可见  "
            record = review(raw, layer, final, single_view=True)
            assert record["event_count"] == len(record["items"]) == 10
            assert record["adjudicated"] is False
            print("PASS", width, "draft replay and complete synthetic record")
            with (root / f"{width}-resume.html").open("x", encoding="utf-8", newline="\n") as out:
                out.write(resume_page(raw, layer, draft, single_view=True))

        # 从浏览器已下载的草稿生成新页面，另起浏览器，验证历史与最终判断。
        subprocess.run(["node", str(script), str(root), "resume"], check=True, timeout=90)
        for width in (1280, 390, 320):
            draft = read_json(root / f"{width}-draft.json")
            result = read_json(root / f"{width}-resume.json")
            assert draft["events"] == result["events"][:2]
            record = review(raw, layer, result, single_view=True)
            assert record["event_count"] == 11 and record["adjudicated"] is False
            assert [row["original"] for row in record["items"]] == layer["markers"]
            first, second, third, *rest = record["items"]
            assert [e["seq"] for e in first["history"]] == [1, 3]
            assert first["original"]["candidate"] == "开口" and first["final"]["value"] == "墙"
            assert first["final"]["reason"] == "合成修订 · 实体"
            assert second["final"] == draft["events"][1]
            assert third["final"]["action"] == "驳回" and third["final"]["value"] is None
            assert all(row["final"]["action"] == "接受" for row in rest)
            print("PASS", width, "10 originals, 11 events, 1 revision and 1 rejection")


if __name__ == "__main__":
    check()
