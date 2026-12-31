"""校对草稿只用仓库自造图，不能用于独立盲标。"""
from copy import deepcopy
import json

import pytest

from packages.A.R03c import review as r
from packages.A.R03c.__main__ import main
from packages.A.R03c.test_review import example

DRAFT = "marker-review-draft-v1"


@pytest.fixture
def case():
    raw, layer, response = example()
    return raw, layer, dict(response, schema=DRAFT, events=response["events"][:2])


def payload(page):
    return json.JSONDecoder().raw_decode(page.split("const data=", 1)[1])[0]


def test_draft_replay_preserves_order_and_escapes(case):
    raw, layer, partial = case
    reason = '</script><p id="surprise">说明</p>'
    partial["events"].append(dict(seq=3, id=partial["events"][0]["id"],
                                  action="驳回", value=None, reason=reason))
    before = deepcopy((layer, partial))
    text = r.resume_page(raw, layer, partial, single_view=True)
    data = payload(text)
    assert reason not in text and text.count("</script>") == 1
    assert data["events"] == partial["events"]
    assert data["draft_schema"] == DRAFT and data["schema"] == r.SCHEMA
    assert data["layer"] == partial["layer"] and data["image"] == partial["image"]
    assert payload(r.page(raw, layer, single_view=True))["events"] == []
    assert (layer, partial) == before
    with pytest.raises(ValueError):
        r.review(raw, layer, partial, single_view=True)
    with pytest.raises(ValueError):
        r.resume_page(raw, layer, partial)


@pytest.mark.parametrize("mode", [
    "null", "empty", "full", "final-schema", "wrong-image", "wrong-layer", "extra", "order",
    "unknown-id", "invalid-value", "no-reason", "unicode", "too-long", "bad-layer", "exhausted",
])
def test_incomplete_only_and_no_crossed_records(case, mode):
    raw, layer, partial = case
    first = partial["events"][0]
    if mode == "null":
        partial = None
    elif mode == "empty":
        partial["events"] = []
    elif mode == "full":
        partial["events"] = example()[2]["events"]
    elif mode == "final-schema":
        partial["schema"] = r.SCHEMA
    elif mode == "wrong-image":
        partial["image"] = "0"*64
    elif mode == "wrong-layer":
        partial["layer"] = "a"*64
    elif mode == "extra":
        partial["adjudicated"] = True
    elif mode == "order":
        first["seq"] = True
    elif mode == "unknown-id":
        first["id"] = "unknown"
    elif mode == "invalid-value":
        first["value"] = None
    elif mode == "no-reason":
        first["reason"] = " "
    elif mode == "unicode":
        first["reason"] = "依据\u202e"
    elif mode == "too-long":
        first["reason"] = "字"*241
    elif mode == "bad-layer":
        layer["markers"][0]["box"][0] += 1
        partial["layer"] = r._digest(layer)
    elif mode == "exhausted":
        partial["events"] = [dict(first, seq=i+1) for i in range(r.MAX_EVENTS-8)]
    else:
        pytest.fail(mode)
    with pytest.raises(ValueError):
        r.resume_page(raw, layer, partial, single_view=True)


def test_last_possible_draft(case):
    raw, layer, partial = case
    n = r.MAX_EVENTS - len(layer["markers"]) + 1
    partial["events"] = [dict(partial["events"][0], seq=i+1) for i in range(n)]
    assert len(payload(r.resume_page(raw, layer, partial, single_view=True))["events"]) == n


def test_cli_separates_partial_final_and_null(case, tmp_path, capsys):
    raw, layer, partial = case
    img, marks, draft, html, out = [tmp_path/name for name in
                                     ("private.png", "m.json", "draft.json", "resume.html", "out.json")]
    img.write_bytes(raw)
    marks.write_text(json.dumps(layer), encoding="utf8")
    draft.write_text(json.dumps(partial), encoding="utf8")
    args = ["--single-view", str(img), str(marks)]
    resume = ["--resume", str(draft)]
    final = ["--receipt", str(draft)]
    assert main(args+[str(html)]+resume) == 0
    first = html.read_bytes()
    assert payload(first.decode())["events"] == partial["events"]
    assert main(args+[str(html)]+resume) == 2 and html.read_bytes() == first
    assert main(args+[str(out)]+final) == 2 and not out.exists()
    assert main(args+[str(out)]+resume) == 2 and not out.exists()
    with pytest.raises(SystemExit) as err:
        main(args+[str(out)]+resume+final)
    assert err.value.code == 2
    for text in ("null", '{"events":[],"events":[]}', json.dumps(example()[2])):
        draft.write_text(text, encoding="utf8")
        target = tmp_path/"new.html"
        assert main(args+[str(target)]+resume) == 2
        assert not target.exists()
    assert "private.png" not in capsys.readouterr().err
    assert img.read_bytes() == raw and html.read_bytes() == first
