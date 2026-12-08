"""六个缺陷修复的行为验证 + 管线端到端验证。"""

import copy
import json

import pytest

import ai.docdiff as mod


def para(text, idx=None):
    block = {"type": "paragraph", "text": text}
    if idx is not None:
        block["id"] = f"p{idx}"
    return block


def table(rows, idx=None):
    block = {"type": "table", "rows": rows}
    if idx is not None:
        block["id"] = f"t{idx}"
    return block


# --------------------------------------------------------------------------- #
# 缺陷 1：对齐按段落粒度 —— 改一句不能整段删除再加一遍
# --------------------------------------------------------------------------- #

def test_paragraph_align_modified_not_delete_plus_insert():
    old = [para("甲方应支付合同金额 100 元", 0), para("第二条 保密义务", 1)]
    new = [para("甲方应支付合同金额 200 元", 0), para("第二条 保密义务", 1)]

    alignment = mod.ddf_paragraph_align(old, new)

    ops = [a["op"] for a in alignment]
    assert ops == ["modified", "equal"]
    modified = alignment[0]
    assert modified["old_index"] == 0 and modified["new_index"] == 0
    # 行内差异只落在变化的字符上（字符级最小差异：1 -> 2）
    joined_old = "".join(s["old"] for s in modified["segments"])
    joined_new = "".join(s["new"] for s in modified["segments"])
    assert joined_old == "1" and joined_new == "2"
    # 未改动段落不产生任何 segment
    assert alignment[1]["segments"] == []


def test_paragraph_align_insert_in_middle_keeps_identity():
    old = [para(f"第{n}条 条款{n}", n) for n in range(3)]
    new = [para("第0条 条款0", 0), para("插入的新条款", 9),
           para("第1条 条款1", 1), para("第2条 条款2", 2)]

    alignment = mod.ddf_paragraph_align(old, new)
    ops = [a["op"] for a in alignment]

    assert ops == ["equal", "inserted", "equal", "equal"]
    inserted = next(a for a in alignment if a["op"] == "inserted")
    assert inserted["old_index"] is None and inserted["new_index"] == 1
    # 后续公共段落仍按原始下标对齐，没有被错位
    assert alignment[2]["old_index"] == 1 and alignment[2]["new_index"] == 2


def test_paragraph_align_handles_garbage_input():
    assert mod.ddf_paragraph_align(1) == []
    result = mod.ddf_paragraph_align(None, [para("x")])
    assert [a["op"] for a in result] == ["inserted"]


# --------------------------------------------------------------------------- #
# 缺陷 2：表格按单元格比对 —— 一个数字变了不能整张表判变更
# --------------------------------------------------------------------------- #

def test_cell_compare_single_cell_change():
    old = table([["项目", "金额"], ["服务费", "100"], ["税费", "6"]])
    new = table([["项目", "金额"], ["服务费", "200"], ["税费", "6"]])

    diff = mod.ddf_cell_compare(old, new)

    assert diff["op"] == "modified"
    changed = diff["changes"]
    assert len(changed) == 1
    assert changed[0]["row"] == 1 and changed[0]["col"] == 1
    assert changed[0]["old"] == "100" and changed[0]["new"] == "200"
    # 其余单元格全部 equal
    equal_cells = [c for r in diff["rows"] for c in r["cells"] if c["op"] == "equal"]
    assert len(equal_cells) == 5


def test_cell_compare_identical_table_is_equal():
    t = table([["a", "b"], ["1", "2"]])
    diff = mod.ddf_cell_compare(t, copy.deepcopy(t))
    assert diff["op"] == "equal" and diff["changes"] == []


def test_cell_compare_row_insertion():
    old = table([["名称"], ["甲"]])
    new = table([["名称"], ["甲"], ["乙"]])
    diff = mod.ddf_cell_compare(old, new)
    assert any(c["op"] == "inserted" for c in diff["changes"])
    assert all(c["op"] == "equal"
               for r in diff["rows"] if r["old_index"] is not None and r["new_index"] is not None
               for c in r["cells"] if c["old"] == c["new"])


# --------------------------------------------------------------------------- #
# 缺陷 3：采纳按偏移重算 —— 采纳一处后后续高亮不能错位
# --------------------------------------------------------------------------- #

def test_offset_recalc_multiple_edits():
    text = "金额100元，税额6元，合计106元"
    edits = [
        {"old_start": 2, "old_end": 5, "new_text": "200"},   # 100 -> 200
        {"old_start": 14, "old_end": 17, "new_text": "212"},  # 106 -> 212
    ]
    result = mod.ddf_offset_recalc(text, edits)

    assert result["text"] == "金额200元，税额6元，合计212元"
    first, second = result["edits"]
    assert result["text"][first["new_start"]:first["new_end"]] == "200"
    assert result["text"][second["new_start"]:second["new_end"]] == "212"
    # 第二处编辑因第一处等长替换而不发生位移（delta 为 0）
    assert second["new_start"] == second["old_start"] + first["delta"]
    assert result["delta"] == 0  # 两处均为等长替换，总长度不变


def test_offset_recalc_insertion_grows_text():
    result = mod.ddf_offset_recalc("ab", [{"old_start": 1, "old_end": 1, "new_text": "XY"}])
    assert result["text"] == "aXYb"
    edit = result["edits"][0]
    assert result["text"][edit["new_start"]:edit["new_end"]] == "XY"
    assert result["delta"] == 2 and result["length"] == 4


def test_offset_recalc_unsorted_and_clamped_edits():
    result = mod.ddf_offset_recalc(
        "abcdef",
        [{"old_start": 3, "old_end": 4, "new_text": "X"},
         {"old_start": 0, "old_end": 1, "new_text": "Y"}],
    )
    assert result["text"] == "YbcXef"
    assert result["edits"][0]["old_start"] == 0  # 已排序


# --------------------------------------------------------------------------- #
# 缺陷 4：编号按序列重建 —— 中间插段后后续编号不能对不上
# --------------------------------------------------------------------------- #

def test_number_rebuild_after_insertion():
    blocks = [
        para("1. 合同主体"),
        para("新增的无编号说明段落"),
        para("3. 付款方式"),   # 旧编号 3，插入后应为 2
        para("4) 违约责任"),
    ]
    result = mod.ddf_number_rebuild(blocks)

    texts = [b["text"] for b in result["blocks"]]
    assert texts[0].startswith("1.")
    assert texts[1] == "新增的无编号说明段落"
    assert texts[2].startswith("2. 付款方式")
    assert texts[3].startswith("3) 违约责任")  # 分隔符保持原样
    assert [m["new_number"] for m in result["mapping"]] == ["1", "2", "3"]
    # 原对象不被修改
    assert blocks[2]["text"] == "3. 付款方式"


def test_number_rebuild_tables_untouched():
    blocks = [para("1. 条款"), table([["1", "2"]]), para("2. 条款")]
    result = mod.ddf_number_rebuild(blocks, start=5)
    assert result["blocks"][0]["text"].startswith("5.")
    assert result["blocks"][2]["text"].startswith("6.")
    assert result["blocks"][1] == table([["1", "2"]])


# --------------------------------------------------------------------------- #
# 缺陷 5：筛选按行映射 —— 只看金额改动后行号不能乱
# --------------------------------------------------------------------------- #

def test_row_mapping_preserves_original_indices():
    old = [para(f"条款{n} 金额 {n}00") for n in range(5)]
    new = [para(f"条款{n} 金额 {n}00" if n % 2 else f"条款{n} 金额 {n}99")
           for n in range(5)]
    diff = mod.build_docdiff(old, new)

    rows = mod.ddf_row_mapping(diff["alignment"], {"op": "modified"})

    assert len(rows) == 3  # 0, 2, 4 被修改
    for filtered in rows:
        original = diff["alignment"][filtered["row"]]
        assert filtered["old_index"] == original["old_index"]
        assert filtered["new_index"] == original["new_index"]
    assert [r["old_index"] for r in rows] == [0, 2, 4]


def test_row_mapping_callable_predicate_and_labels():
    old = [para("服务费 100"), para("保密条款"), para("税费 6")]
    new = [para("服务费 200"), para("保密条款"), para("税费 9")]
    diff = mod.build_docdiff(old, new)

    money_only = mod.ddf_row_mapping(
        diff["alignment"],
        lambda e: e["op"] != "equal" and "费" in mod._block_text(e.get("new") or e.get("old")),
    )
    assert len(money_only) == 2
    rendered = mod.render_docdiff(diff, predicate=lambda e: e["op"] != "equal")
    # 标签里保留两侧原始行号，而不是筛选后重新编号
    assert "[  0|  0]" in rendered and "[  2|  2]" in rendered
    assert "[  1|  1]" not in rendered


# --------------------------------------------------------------------------- #
# 缺陷 6：渲染按双边滚动 —— 两侧滚动位置按锚点同步
# --------------------------------------------------------------------------- #

def test_dual_scroll_maps_position_across_sides():
    old = [para(f"段落{n}") for n in range(6)]
    new = [para("段落0"), para("插入段落"), para("段落1"),
           para("段落2"), para("段落3"), para("段落4"), para("段落5")]
    alignment = mod.ddf_paragraph_align(old, new)
    scroll = mod.ddf_dual_scroll(alignment, position=0, side="old", viewport=3)

    anchors = scroll["anchors"]
    assert len(anchors) == len(alignment)
    # 每个锚点两侧 top 成对，插入行只占新侧但通过统一行高保持对齐
    assert all(a["old_top"] == a["new_top"] for a in anchors)

    # 在旧侧滚到第 3 个锚点，映射到新侧应落在同一锚点
    pos = anchors[3]["old_top"]
    mapped = mod.ddf_dual_scroll(alignment, position=pos, side="old", viewport=3)
    assert mapped["new_scroll"] == anchors[3]["new_top"]


def test_dual_scroll_clamps_to_viewport():
    alignment = mod.ddf_paragraph_align([para("x")], [para("x")])
    scroll = mod.ddf_dual_scroll(alignment, position=9999, side="new", viewport=10)
    assert scroll["new_scroll"] <= max(0, scroll["content_height"] - 10)


# --------------------------------------------------------------------------- #
# 管线：加载 / 构建 / 渲染 / 校验 / 指标 / 审计 / 兜底 / 确定性 / 回放
# --------------------------------------------------------------------------- #

def test_load_docdiff_sources(tmp_path):
    doc = {"blocks": [para("a"), table([["x"]]), "坏块", {"type": "table"}]}
    loaded = mod.load_docdiff(doc)
    assert len(loaded["blocks"]) == 2 and loaded["meta"]["warnings"]

    p = tmp_path / "doc.json"
    p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    assert len(mod.load_docdiff(p)["blocks"]) == 2

    assert len(mod.load_docdiff(json.dumps(doc, ensure_ascii=False))["blocks"]) == 2
    assert mod.load_docdiff(1)["meta"].get("load_error")
    assert mod.load_docdiff('{"not": "blocks"}')["meta"].get("load_error")


def test_build_pipeline_end_to_end():
    old = {"blocks": [para("金额 100"), table([["金额", "100"], ["税", "6"]]),
                      para("1. 原条款"), para("保持不变")]}
    new = {"blocks": [para("金额 200"), table([["金额", "200"], ["税", "6"]]),
                      para("1. 原条款"), para("插入条款"), para("保持不变")]}
    diff = mod.build_docdiff(old, new)

    assert mod.validate_docdiff(diff)["ok"]
    ids = [c["id"] for c in diff["changes"]]
    assert len(ids) == len(set(ids))
    # 表格变更只登记一个单元格子变更
    cell_changes = [c for c in diff["changes"] if c.get("type") == "cell"]
    assert len(cell_changes) == 1 and cell_changes[0]["col"] == 1

    stats = mod.metrics_docdiff(diff)
    assert stats["modified"] == 2 and stats["inserted"] == 1
    assert stats["cell_changes"] == 1 and stats["inline_changes"] >= 1

    text = mod.render_docdiff(diff)
    assert "200" in text and "插入条款" in text
    html = mod.render_docdiff(diff, mode="html")
    assert html.startswith('<div class="docdiff">') and "<ins>" in html


def test_audit_is_deterministic_and_stable():
    old, new = [para("a 1")], [para("a 2")]
    check = mod.determinism_docdiff(old, new)
    assert check["deterministic"]
    assert check["audit_a"]["audit_id"] == check["audit_b"]["audit_id"]
    # 审计摘要不含易变字段：同输入重复构建哈希一致
    assert mod.audit_docdiff(mod.build_docdiff(old, new))["audit_id"] == \
           mod.audit_docdiff(mod.build_docdiff(old, new))["audit_id"]


def test_fallback_degraded_mode():
    diff = mod.fallback_docdiff(1, 2, error="boom")
    assert isinstance(diff, dict) and diff["alignment"] == []

    class BoomDoc:
        pass

    # 正常输入走标准管线，不标降级
    good = mod.fallback_docdiff([para("a")], [para("b")])
    assert good["degraded"] is False


def test_replay_accept_and_reject_block_level():
    old = {"blocks": [para("金额 100"), para("保留段落"), para("待删段落")]}
    new = {"blocks": [para("金额 200"), para("保留段落"), para("新段落")]}
    diff = mod.build_docdiff(old, new)

    by_row = {c["row"]: c["id"] for c in diff["changes"] if "parent_id" not in c}
    # 全部拒绝：合并结果等于旧文档
    rejected = mod.replay_docdiff(diff, {})
    assert [b["text"] for b in rejected["blocks"]] == [b["text"] for b in old["blocks"]]

    # 全部采纳：合并结果等于新文档（block 粒度）
    decisions = {cid: "accept" for cid in by_row.values()}
    accepted = mod.replay_docdiff(diff, decisions)
    assert [b["text"] for b in accepted["blocks"]] == \
           [b["text"] for b in new["blocks"]]


def test_replay_inline_segment_accept_uses_offset_recalc():
    old = {"blocks": [para("总价 100 元，优惠 10 元")]}
    new = {"blocks": [para("总价 200 元，优惠 20 元")]}
    diff = mod.build_docdiff(old, new)
    segment_ids = [c["id"] for c in diff["changes"] if c.get("type") == "inline"]
    assert segment_ids

    # 只采纳第一处行内修改，第二处保留旧值，偏移由 ddf_offset_recalc 重算
    result = mod.replay_docdiff(diff, {segment_ids[0]: "accept"})
    text = result["blocks"][0]["text"]
    assert "总价 200" in text
    assert "优惠 10 元" in text and "优惠 20" not in text


def test_replay_cell_level_accept():
    old = {"blocks": [table([["项目", "金额"], ["服务费", "100"], ["税费", "6"]])]}
    new = {"blocks": [table([["项目", "金额"], ["服务费", "200"], ["税费", "9"]])]}
    diff = mod.build_docdiff(old, new)
    cell_ids = [c["id"] for c in diff["changes"] if c.get("type") == "cell"]
    assert len(cell_ids) == 2

    result = mod.replay_docdiff(diff, {cell_ids[0]: "accept"})
    rows = result["blocks"][0]["rows"]
    assert rows[1][1] == "200"  # 采纳
    assert rows[2][1] == "6"    # 未采纳，保留旧值


def test_contract_style_single_arg_calls_never_raise():
    # 对应 tests/test_docdiff.py 的 (1,) 调用约定
    for name in ["ddf_paragraph_align", "ddf_cell_compare", "ddf_offset_recalc",
                 "ddf_number_rebuild", "ddf_row_mapping", "ddf_dual_scroll",
                 "load_docdiff", "build_docdiff", "render_docdiff",
                 "validate_docdiff", "metrics_docdiff", "audit_docdiff",
                 "fallback_docdiff", "determinism_docdiff", "replay_docdiff"]:
        assert getattr(mod, name)(1) is not None
