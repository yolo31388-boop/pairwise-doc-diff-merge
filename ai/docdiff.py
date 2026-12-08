"""文档版本对比与改动采纳。

数据模型
--------
文档 ``doc`` 是 ``{"blocks": [block, ...]}``（也可直接传 block 列表）。
block 有两类：

- 段落：``{"id", "type": "paragraph", "text"}``
- 表格：``{"id", "type": "table", "rows": [[cell, ...]]}``，cell 为纯文本

对齐结果 alignment 是若干条记录，每条记录描述左右两侧的一个行对：

- ``op``：``equal`` / ``modified`` / ``inserted`` / ``deleted``
- ``old`` / ``new``：两侧 block，缺失侧为 ``None``
- ``old_index`` / ``new_index``：两侧**原始文档**下标（筛选、滚动都靠它映射）
- ``segments``：段落级修改的行内差异
- ``cells``：表格级修改的单元格差异

六个 ``ddf_*`` 原语分别对应六个被修掉的缺陷：

1. ``ddf_paragraph_align`` —— 对齐按段落粒度（不再整段删除再加一遍）
2. ``ddf_cell_compare``     —— 表格按单元格比对（不再一格改、整表判变）
3. ``ddf_offset_recalc``    —— 采纳按偏移重算（采纳后高亮不再错位）
4. ``ddf_number_rebuild``   —— 编号按序列重建（插入段落后续编号不再错乱）
5. ``ddf_row_mapping``      —— 筛选按行映射（筛选后行号不再乱）
6. ``ddf_dual_scroll``      —— 渲染按双边滚动（两侧位置按锚点同步）
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from difflib import SequenceMatcher
from pathlib import Path

__all__ = [
    "ddf_paragraph_align",
    "ddf_cell_compare",
    "ddf_offset_recalc",
    "ddf_number_rebuild",
    "ddf_row_mapping",
    "ddf_dual_scroll",
    "load_docdiff",
    "build_docdiff",
    "render_docdiff",
    "validate_docdiff",
    "metrics_docdiff",
    "audit_docdiff",
    "fallback_docdiff",
    "determinism_docdiff",
    "replay_docdiff",
]


# --------------------------------------------------------------------------- #
# 通用工具
# --------------------------------------------------------------------------- #

def _coerce_blocks(doc):
    """把任意入参安全转成 block 列表；非法输入（如 1）得到空列表，不抛异常。"""
    if doc is None:
        return []
    if isinstance(doc, dict):
        if isinstance(doc.get("blocks"), list):
            return list(doc["blocks"])
        return []
    if isinstance(doc, (list, tuple)):
        return list(doc)
    return []


def _block_type(block):
    if isinstance(block, dict):
        return block.get("type", "paragraph")
    return "paragraph"


def _block_text(block):
    if isinstance(block, dict):
        if block.get("type") == "table":
            return json.dumps(block.get("rows", []), ensure_ascii=False, sort_keys=True)
        return str(block.get("text", ""))
    return str(block) if block is not None else ""


def _block_id(block, fallback):
    if isinstance(block, dict) and block.get("id") is not None:
        return str(block["id"])
    return f"b{fallback:04d}"


def _block_key(block):
    """SequenceMatcher 使用的可哈希比较键。"""
    if _block_type(block) == "table":
        rows = block.get("rows", []) if isinstance(block, dict) else []
        return ("table", tuple(tuple(str(c) for c in row) for row in rows))
    return ("paragraph", _block_text(block))


def _inline_segments(old_text, new_text):
    """字符级行内差异，返回 equal/delete/insert/replace 片段。"""
    segments = []
    matcher = SequenceMatcher(a=old_text, b=new_text, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        segments.append({
            "op": tag,
            "old": old_text[i1:i2],
            "new": new_text[j1:j2],
            "old_start": i1,
            "old_end": i2,
            "new_start": j1,
            "new_end": j2,
        })
    return segments


def _block_height(block, width=80):
    """估算 block 在渲染侧占据的行数，用于双边滚动锚点。"""
    if block is None:
        return 1
    if _block_type(block) == "table":
        rows = block.get("rows", []) if isinstance(block, dict) else []
        return max(1, len(rows))
    text = _block_text(block)
    if not text:
        return 1
    return max(1, math.ceil(max(len(line) for line in text.splitlines() or [""]) / width),
               text.count("\n") + 1)


# --------------------------------------------------------------------------- #
# 1. 对齐按段落粒度
# --------------------------------------------------------------------------- #

def ddf_paragraph_align(old_doc, new_doc=None):
    """按段落（block）粒度对齐两个文档。

    用 LCS 找公共段落序列，未匹配部分在同位置配对成 ``modified``，
    而不是把整个旧段落标删除、新段落标插入。修改对附带字符级
    ``segments``，供渲染层做行内高亮。
    """
    old_blocks = _coerce_blocks(old_doc)
    new_blocks = _coerce_blocks(new_doc)
    old_keys = [_block_key(b) for b in old_blocks]
    new_keys = [_block_key(b) for b in new_blocks]

    matcher = SequenceMatcher(a=old_keys, b=new_keys, autojunk=False)
    alignment = []

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                ob, nb = old_blocks[i1 + k], new_blocks[j1 + k]
                alignment.append({
                    "op": "equal",
                    "old": ob,
                    "new": nb,
                    "old_index": i1 + k,
                    "new_index": j1 + k,
                    "segments": [],
                })
        elif tag == "delete":
            for k in range(i1, i2):
                alignment.append({
                    "op": "deleted",
                    "old": old_blocks[k],
                    "new": None,
                    "old_index": k,
                    "new_index": None,
                    "segments": [],
                })
        elif tag == "insert":
            for k in range(j1, j2):
                alignment.append({
                    "op": "inserted",
                    "old": None,
                    "new": new_blocks[k],
                    "old_index": None,
                    "new_index": k,
                    "segments": [],
                })
        else:  # replace：同位置配对为 modified，剩余才是删除/插入
            paired = min(i2 - i1, j2 - j1)
            for k in range(paired):
                ob, nb = old_blocks[i1 + k], new_blocks[j1 + k]
                entry = {
                    "op": "modified",
                    "old": ob,
                    "new": nb,
                    "old_index": i1 + k,
                    "new_index": j1 + k,
                    "segments": [],
                }
                if _block_type(ob) != "table" and _block_type(nb) != "table":
                    entry["segments"] = _inline_segments(
                        _block_text(ob), _block_text(nb)
                    )
                alignment.append(entry)
            for k in range(i1 + paired, i2):
                alignment.append({
                    "op": "deleted",
                    "old": old_blocks[k],
                    "new": None,
                    "old_index": k,
                    "new_index": None,
                    "segments": [],
                })
            for k in range(j1 + paired, j2):
                alignment.append({
                    "op": "inserted",
                    "old": None,
                    "new": new_blocks[k],
                    "old_index": None,
                    "new_index": k,
                    "segments": [],
                })

    return alignment


# --------------------------------------------------------------------------- #
# 2. 表格按单元格比对
# --------------------------------------------------------------------------- #

def ddf_cell_compare(old_table, new_table=None):
    """两张表逐行、逐单元格比对。

    行先做一次 LCS 对齐（允许插行/删行），配对行再逐格比较；
    只有真正变化的单元格标 ``modified``，其余标 ``equal``，
    避免“一个数字变了整张表判变更”。
    """
    old_rows = old_table.get("rows", []) if isinstance(old_table, dict) else []
    new_rows = new_table.get("rows", []) if isinstance(new_table, dict) else []
    old_rows = [list(r) for r in old_rows]
    new_rows = [list(r) for r in new_rows]

    matcher = SequenceMatcher(
        a=[tuple(str(c) for c in r) for r in old_rows],
        b=[tuple(str(c) for c in r) for r in new_rows],
        autojunk=False,
    )

    row_entries = []
    changes = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                row_entries.append(_cell_row_entry(
                    old_rows[i1 + k], new_rows[j1 + k], i1 + k, j1 + k, changes
                ))
        elif tag == "delete":
            for k in range(i1, i2):
                row_entries.append(_cell_row_entry(
                    old_rows[k], [], k, None, changes
                ))
        elif tag == "insert":
            for k in range(j1, j2):
                row_entries.append(_cell_row_entry(
                    [], new_rows[k], None, k, changes
                ))
        else:
            paired = min(i2 - i1, j2 - j1)
            for k in range(paired):
                row_entries.append(_cell_row_entry(
                    old_rows[i1 + k], new_rows[j1 + k], i1 + k, j1 + k, changes
                ))
            for k in range(i1 + paired, i2):
                row_entries.append(_cell_row_entry(old_rows[k], [], k, None, changes))
            for k in range(j1 + paired, j2):
                row_entries.append(_cell_row_entry([], new_rows[k], None, k, changes))

    op = "equal" if not changes else "modified"
    return {
        "op": op,
        "old_rows": len(old_rows),
        "new_rows": len(new_rows),
        "rows": row_entries,
        "changes": changes,
    }


def _cell_row_entry(old_row, new_row, old_index, new_index, changes):
    width = max(len(old_row), len(new_row))
    cells = []
    row_op = "equal"
    for col in range(width):
        old_val = old_row[col] if col < len(old_row) else None
        new_val = new_row[col] if col < len(new_row) else None
        if old_val == new_val:
            cell_op = "equal"
        elif old_val is None:
            cell_op = "inserted"
        elif new_val is None:
            cell_op = "deleted"
        else:
            cell_op = "modified"
        if cell_op != "equal":
            row_op = "modified"
            changes.append({
                "type": "cell",
                "row": new_index if new_index is not None else old_index,
                "col": col,
                "old": old_val,
                "new": new_val,
                "op": cell_op,
            })
        cells.append({"old": old_val, "new": new_val, "op": cell_op, "col": col})
    return {
        "op": row_op,
        "old_index": old_index,
        "new_index": new_index,
        "cells": cells,
    }


# --------------------------------------------------------------------------- #
# 3. 采纳按偏移重算
# --------------------------------------------------------------------------- #

def ddf_offset_recalc(original, edits=None, base=0):
    """在原始文本上按顺序应用多处替换，重算每处编辑在新文本中的偏移。

    ``edits`` 为 ``[{"old_start", "old_end", "new_text"}, ...]``（相对
    original 的偏移，允许乱序）。返回每条编辑采纳后的 ``new_start`` /
    ``new_end``、累计位移 ``delta`` 以及合并后的文本。多处编辑互不
    覆盖，高亮位置随采纳结果整体平移而不是错位。
    """
    text = "" if original is None else str(original)
    base = int(base) if isinstance(base, (int, float)) else 0

    normalized = []
    for edit in edits or []:
        if not isinstance(edit, dict):
            continue
        start = edit.get("old_start", edit.get("start"))
        end = edit.get("old_end", edit.get("end"))
        if not isinstance(start, int) or not isinstance(end, int):
            continue
        start = max(0, min(start, len(text)))
        end = max(start, min(end, len(text)))
        normalized.append({
            "old_start": start,
            "old_end": end,
            "new_text": str(edit.get("new_text", edit.get("text", ""))),
        })
    normalized.sort(key=lambda e: (e["old_start"], e["old_end"]))

    result = []
    cursor = 0
    delta = 0
    for edit in normalized:
        start, end = edit["old_start"], edit["old_end"]
        replacement = edit["new_text"]
        result.append(text[cursor:start])
        result.append(replacement)
        new_start = base + start + delta
        new_end = new_start + len(replacement)
        edit.update({
            "new_start": new_start,
            "new_end": new_end,
            "delta": len(replacement) - (end - start),
        })
        delta += len(replacement) - (end - start)
        cursor = end
    result.append(text[cursor:])

    return {
        "text": "".join(result),
        "edits": normalized,
        "delta": delta,
        "length": len(text) + delta,
        "base": base,
    }


# --------------------------------------------------------------------------- #
# 4. 编号按序列重建
# --------------------------------------------------------------------------- #

_NUM_RE = re.compile(r"^(?P<lead>\s*)(?P<num>\d+(?:\.\d+)*)(?P<sep>[.)])(?P<gap>\s+)")


def ddf_number_rebuild(blocks, start=1):
    """对带数字编号的段落按出现顺序重新编号。

    只重写编号 token、保留分隔符与正文；表格和无编号段落不动，
    计数器不被它们打断。返回新 block 列表（不改原对象）和
    ``旧编号 -> 新编号`` 的映射，插入段落后后续编号不再错位。
    """
    start = start if isinstance(start, int) and start >= 1 else 1
    rebuilt = []
    mapping = []
    counter = start

    for pos, block in enumerate(_coerce_blocks(blocks)):
        new_block = copy.deepcopy(block)
        if _block_type(new_block) == "paragraph":
            text = str(new_block.get("text", ""))
            match = _NUM_RE.match(text)
            if match:
                old_num = match.group("num")
                new_num = str(counter)
                new_block["text"] = (
                    match.group("lead") + new_num + match.group("sep")
                    + match.group("gap") + text[match.end():]
                )
                mapping.append({
                    "block_index": pos,
                    "old_number": old_num,
                    "new_number": new_num,
                })
                counter += 1
        rebuilt.append(new_block)

    return {"blocks": rebuilt, "mapping": mapping, "next_number": counter}


# --------------------------------------------------------------------------- #
# 5. 筛选按行映射
# --------------------------------------------------------------------------- #

def ddf_row_mapping(alignment, predicate=None):
    """按条件筛选对齐行，同时保留两侧原始行号映射。

    过滤后的每一行仍带 ``old_index`` / ``new_index``（原文档下标）
    与自身的展示行号 ``row``，所以“只看金额改动”后行号不会重排错乱。
    ``predicate`` 可以是 dict（字段相等条件，支持 ``op`` 列表）或
    callable；为空时返回全部行。
    """
    if isinstance(alignment, dict):
        alignment = alignment.get("alignment", [])
    alignment = alignment if isinstance(alignment, list) else []

    def matches(entry):
        if predicate is None:
            return True
        if callable(predicate):
            return bool(predicate(entry))
        if isinstance(predicate, dict):
            for key, value in predicate.items():
                if key == "op":
                    wanted = value if isinstance(value, (list, tuple, set)) else [value]
                    if entry.get("op") not in wanted:
                        return False
                elif entry.get(key) != value:
                    return False
            return True
        return bool(predicate)

    rows = []
    for row, entry in enumerate(alignment):
        if not matches(entry):
            continue
        rows.append({
            "row": row,
            "op": entry.get("op"),
            "old_index": entry.get("old_index"),
            "new_index": entry.get("new_index"),
            "old": entry.get("old"),
            "new": entry.get("new"),
            "entry": entry,
        })
    return rows


# --------------------------------------------------------------------------- #
# 6. 渲染按双边滚动
# --------------------------------------------------------------------------- #

def ddf_dual_scroll(alignment, position=0, side="old", viewport=10, width=80):
    """计算双边同步滚动位置。

    为每条对齐记录生成锚点（两侧各自的累计顶部偏移与行高），
    给定一侧的滚动位置即可映射出另一侧的滚动位置，并按视口高度
    夹紧。单侧插入/删除行不会让两侧锚点错位。
    """
    if isinstance(alignment, dict):
        alignment = alignment.get("alignment", [])
    alignment = alignment if isinstance(alignment, list) else []
    viewport = viewport if isinstance(viewport, int) and viewport > 0 else 10
    position = position if isinstance(position, int) and position >= 0 else 0
    side = side if side in ("old", "new") else "old"

    anchors = []
    old_top = new_top = 0
    for row, entry in enumerate(alignment):
        height_old = _block_height(entry.get("old"), width)
        height_new = _block_height(entry.get("new"), width)
        height = max(height_old, height_new, 1)
        anchors.append({
            "row": row,
            "op": entry.get("op"),
            "old_index": entry.get("old_index"),
            "new_index": entry.get("new_index"),
            "old_top": old_top,
            "new_top": new_top,
            "height": height,
        })
        old_top += height
        new_top += height

    old_content = new_content = old_top  # 配对行同高，两侧内容高度一致
    target_side = "new" if side == "old" else "old"
    source_key = f"{side}_top"

    mapped = anchors[-1][target_side + "_top"] if anchors else 0
    for anchor in anchors:
        if anchor[source_key] <= position < anchor[source_key] + anchor["height"]:
            mapped = anchor[target_side + "_top"]
            break
    else:
        if anchors and position >= anchors[-1][source_key]:
            mapped = anchors[-1][target_side + "_top"]

    def clamp(value, content_height):
        return max(0, min(value, max(0, content_height - viewport)))

    if side == "old":
        old_scroll, new_scroll = clamp(position, old_content), clamp(mapped, new_content)
    else:
        new_scroll, old_scroll = clamp(position, new_content), clamp(mapped, old_content)

    return {
        "old_scroll": old_scroll,
        "new_scroll": new_scroll,
        "viewport": viewport,
        "content_height": old_content,
        "anchors": anchors,
    }


# --------------------------------------------------------------------------- #
# 管线：加载 / 构建 / 渲染
# --------------------------------------------------------------------------- #

def load_docdiff(source):
    """加载文档：dict / block 列表 / JSON 字符串 / JSON 文件路径均可。

    任何异常都收敛为带 ``load_error`` 的空文档，绝不向上抛。
    """
    try:
        if source is None:
            data = {}
        elif isinstance(source, (dict, list)):
            data = source
        elif isinstance(source, (str, Path)):
            path = Path(source)
            text = path.read_text(encoding="utf-8") if path.exists() else str(source)
            data = json.loads(text)
        else:
            raise TypeError(f"unsupported source type: {type(source).__name__}")

        if isinstance(data, list):
            data = {"blocks": data}
        blocks = data.get("blocks") if isinstance(data, dict) else None
        if not isinstance(blocks, list):
            raise ValueError("document must contain a 'blocks' list")

        valid, warnings = [], []
        for idx, block in enumerate(blocks):
            if not isinstance(block, dict) or "type" not in block:
                warnings.append(f"block[{idx}] skipped: invalid shape")
                continue
            if block["type"] == "table" and not isinstance(block.get("rows"), list):
                warnings.append(f"block[{idx}] skipped: table rows must be a list")
                continue
            valid.append(block)

        meta = {k: v for k, v in data.items() if k != "blocks"}
        meta["warnings"] = warnings
        return {"blocks": valid, "meta": meta}
    except Exception as exc:  # 输入不可信，统一兜底
        return {"blocks": [], "meta": {"load_error": f"{type(exc).__name__}: {exc}"}}


def build_docdiff(old_doc, new_doc=None):
    """完整对比管线：段落对齐 -> 表格单元格比对 -> 变更登记 -> 滚动锚点。"""
    old_loaded = load_docdiff(old_doc)
    new_loaded = load_docdiff(new_doc)
    old_blocks = old_loaded["blocks"]
    new_blocks = new_loaded["blocks"]

    alignment = ddf_paragraph_align(old_blocks, new_blocks)
    changes = []
    sequence = 0

    def next_id():
        nonlocal sequence
        sequence += 1
        return f"c{sequence:04d}"

    for row, entry in enumerate(alignment):
        entry["row"] = row
        op = entry["op"]
        if op == "equal":
            continue

        block_id = _block_id(
            entry["new"] if entry["new"] is not None else entry["old"], row
        )
        change = {
            "id": next_id(),
            "type": f"paragraph_{op}" if _block_type(
                entry.get("new") or entry.get("old")) != "table" else f"table_{op}",
            "row": row,
            "old_index": entry["old_index"],
            "new_index": entry["new_index"],
            "block_id": block_id,
        }

        if op == "modified" and _block_type(entry["old"]) == "table":
            cell_diff = ddf_cell_compare(entry["old"], entry["new"])
            entry["cells"] = cell_diff["rows"]
            change["cell_changes"] = []
            changes.append(change)  # 父变更先登记，子记录挂在其后
            for cell_change in cell_diff["changes"]:
                cell_id = f"{change['id']}:r{cell_change['row']}c{cell_change['col']}"
                record = dict(cell_change)
                record["id"] = cell_id
                record["parent_id"] = change["id"]
                change["cell_changes"].append(record)
                changes.append(record)
        elif op == "modified":
            change["segments"] = []
            changes.append(change)
            for seg_idx, segment in enumerate(entry["segments"]):
                record = dict(segment)
                record["id"] = f"{change['id']}:s{seg_idx}"
                record["parent_id"] = change["id"]
                record["type"] = "inline"
                record["row"] = row
                change["segments"].append(record)
                changes.append(record)
        else:
            changes.append(change)

    scroll = ddf_dual_scroll(alignment)
    stats = _compute_stats(alignment, changes)
    return {
        "version": 1,
        "old": {"blocks": old_blocks, "meta": old_loaded.get("meta", {})},
        "new": {"blocks": new_blocks, "meta": new_loaded.get("meta", {})},
        "alignment": alignment,
        "changes": changes,
        "anchors": scroll["anchors"],
        "stats": stats,
        "degraded": False,
    }


def _compute_stats(alignment, changes):
    stats = {"equal": 0, "modified": 0, "inserted": 0, "deleted": 0,
             "cell_changes": 0, "inline_changes": 0}
    for entry in alignment:
        stats[entry["op"]] = stats.get(entry["op"], 0) + 1
    for change in changes:
        if change.get("type") == "cell":
            stats["cell_changes"] += 1
        if change.get("type") == "inline":
            stats["inline_changes"] += 1
    stats["old_blocks"] = sum(1 for e in alignment if e.get("old") is not None)
    stats["new_blocks"] = sum(1 for e in alignment if e.get("new") is not None)
    return stats


# --------------------------------------------------------------------------- #
# 渲染
# --------------------------------------------------------------------------- #

_PREFIX = {"equal": "  ", "modified": "~ ", "inserted": "+ ", "deleted": "- "}


def render_docdiff(diff, mode="text", predicate=None):
    """渲染对比结果。

    text 模式带原始行号标签；html 模式输出带 class 的转义片段。
    筛选通过 ``ddf_row_mapping`` 完成，标签始终使用原文档下标。
    """
    if isinstance(diff, dict) and "alignment" in diff:
        alignment = diff["alignment"]
    else:
        alignment = diff if isinstance(diff, list) else []
    rows = ddf_row_mapping(alignment, predicate)

    if mode == "html":
        return _render_html(rows)
    return _render_text(rows)


def _index_label(entry_row):
    old_idx = entry_row["old_index"]
    new_idx = entry_row["new_index"]
    left = "-" if old_idx is None else str(old_idx)
    right = "-" if new_idx is None else str(new_idx)
    return f"[{left:>3}|{right:>3}]"


def _render_text(rows):
    lines = []
    for entry_row in rows:
        entry = entry_row["entry"]
        op = entry["op"]
        label = _index_label(entry_row)
        prefix = _PREFIX.get(op, "? ")
        old_block, new_block = entry.get("old"), entry.get("new")

        if op == "modified" and _block_type(old_block) == "table":
            lines.append(f"{label} {prefix}表格变更：")
            for row_entry in entry.get("cells", []):
                cells = []
                for cell in row_entry["cells"]:
                    if cell["op"] == "equal":
                        cells.append(str(cell["new"]))
                    else:
                        cells.append(
                            f"[{cell['op']} {cell['old']!r} -> {cell['new']!r}]"
                        )
                lines.append(f"        行{row_entry.get('new_index')}: " + " | ".join(cells))
            continue

        if op == "modified" and entry.get("segments"):
            lines.append(f"{label} {prefix}{_flatten_segments(entry['segments'])}")
        elif op == "deleted":
            lines.append(f"{label} {prefix}{_block_text(old_block)}")
        elif op == "inserted":
            lines.append(f"{label} {prefix}{_block_text(new_block)}")
        else:
            lines.append(f"{label} {prefix}{_block_text(new_block)}")
    return "\n".join(lines)


def _flatten_segments(segments):
    parts = []
    for segment in segments:
        if segment["op"] == "delete":
            parts.append(f"[-{segment['old']}-]")
        elif segment["op"] == "insert":
            parts.append(f"[+{segment['new']}+]")
        else:
            parts.append(f"[~-{segment['old']}-+{segment['new']}+~]")
    return "".join(parts)


def _render_html(rows):
    parts = ['<div class="docdiff">']
    for entry_row in rows:
        entry = entry_row["entry"]
        op = entry["op"]
        label = _index_label(entry_row)
        old_block = entry.get("old")
        if op == "modified" and _block_type(old_block) == "table":
            parts.append(f'<div class="row table-modified">{_esc(label)} 表格变更：')
            parts.append("<table>")
            for row_entry in entry.get("cells", []):
                parts.append("<tr>")
                for cell in row_entry["cells"]:
                    parts.append(
                        f'<td class="cell-{cell["op"]}">{_esc(cell["new"])}</td>'
                    )
                parts.append("</tr>")
            parts.append("</table></div>")
            continue

        if op == "modified" and entry.get("segments"):
            body = _inline_html(_block_text(old_block), _block_text(entry.get("new")))
        elif op == "deleted":
            body = f'<del>{_esc(_block_text(old_block))}</del>'
        elif op == "inserted":
            body = f'<ins>{_esc(_block_text(entry.get("new")))}</ins>'
        else:
            body = _esc(_block_text(entry.get("new")))
        parts.append(f'<div class="row row-{op}">{_esc(label)} {body}</div>')
    parts.append("</div>")
    return "".join(parts)


def _inline_html(old_text, new_text):
    out = []
    matcher = SequenceMatcher(a=old_text, b=new_text, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            out.append(_esc(new_text[j1:j2]))
        elif tag == "delete":
            out.append(f'<del>{_esc(old_text[i1:i2])}</del>')
        elif tag == "insert":
            out.append(f'<ins>{_esc(new_text[j1:j2])}</ins>')
        else:
            out.append(f'<del>{_esc(old_text[i1:i2])}</del>'
                       f'<ins>{_esc(new_text[j1:j2])}</ins>')
    return "".join(out)


def _esc(value):
    return (str(value).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


# --------------------------------------------------------------------------- #
# 校验 / 指标 / 审计
# --------------------------------------------------------------------------- #

def validate_docdiff(diff):
    """结构校验，返回错误与告警列表；非法输入得到 ok=False 而不是抛异常。"""
    errors, warnings = [], []
    if not isinstance(diff, dict):
        errors.append("diff must be a dict")
        return {"ok": False, "errors": errors, "warnings": warnings}

    alignment = diff.get("alignment")
    if not isinstance(alignment, list):
        errors.append("missing or invalid 'alignment' list")
        alignment = []

    valid_ops = {"equal", "modified", "inserted", "deleted"}
    seen_rows = set()
    for i, entry in enumerate(alignment):
        if not isinstance(entry, dict):
            errors.append(f"alignment[{i}] is not a dict")
            continue
        if entry.get("op") not in valid_ops:
            errors.append(f"alignment[{i}] has invalid op: {entry.get('op')!r}")
        if entry.get("old") is None and entry.get("new") is None:
            errors.append(f"alignment[{i}] has neither old nor new block")
        row = entry.get("row")
        if row is not None:
            if row in seen_rows:
                warnings.append(f"duplicate row index {row}")
            seen_rows.add(row)
        if entry.get("op") == "modified" and not entry.get("segments") and \
                _block_type(entry.get("old")) != "table":
            warnings.append(f"alignment[{i}] modified without inline segments")

    changes = diff.get("changes", [])
    if not isinstance(changes, list):
        errors.append("'changes' must be a list")
    else:
        ids = [c.get("id") for c in changes if isinstance(c, dict)]
        if len(ids) != len(set(ids)):
            errors.append("duplicate change ids")

    if diff.get("degraded"):
        warnings.append("diff was produced in degraded fallback mode")
    return {"ok": not errors, "errors": errors, "warnings": warnings}


def metrics_docdiff(diff):
    """汇总对比指标：各类 block 变更数、单元格/行内变更数、采纳率。"""
    if not isinstance(diff, dict):
        return {}
    alignment = diff.get("alignment", [])
    stats = {op: 0 for op in ("equal", "modified", "inserted", "deleted")}
    cell_changes = inline_changes = 0

    for entry in alignment:
        if not isinstance(entry, dict):
            continue
        stats[entry["op"]] = stats.get(entry["op"], 0) + 1
        if entry.get("op") == "modified" and _block_type(entry.get("old")) == "table":
            cell_changes += sum(
                1 for row_entry in entry.get("cells", [])
                for cell in row_entry.get("cells", []) if cell.get("op") != "equal"
            )
        inline_changes += len(entry.get("segments", []))

    stats["cell_changes"] = cell_changes
    stats["inline_changes"] = inline_changes
    stats["old_blocks"] = sum(1 for e in alignment if e.get("old") is not None)
    stats["new_blocks"] = sum(1 for e in alignment if e.get("new") is not None)
    change_blocks = stats["modified"] + stats["inserted"] + stats["deleted"]
    stats["changed_blocks"] = change_blocks
    stats["change_ratio"] = (
        round(change_blocks / stats["new_blocks"], 4) if stats["new_blocks"] else 0.0
    )

    decisions = diff.get("decisions")
    if isinstance(decisions, dict) and decisions:
        accepted = sum(1 for v in decisions.values() if v == "accept")
        stats["accepted"] = accepted
        stats["rejected"] = sum(1 for v in decisions.values() if v == "reject")
        stats["acceptance_ratio"] = round(accepted / len(decisions), 4)
    return stats


def audit_docdiff(diff):
    """对对比结果做确定性审计：规范化 JSON 后取 sha256，不含时间戳。"""
    payload = diff if isinstance(diff, dict) else {"value": diff}
    canonical = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    changes = payload.get("changes", []) if isinstance(payload, dict) else []
    change_ids = [c.get("id") for c in changes if isinstance(c, dict)]
    return {
        "audit_id": digest,
        "canonical_length": len(canonical),
        "change_count": len(changes),
        "change_ids": change_ids,
        "degraded": bool(payload.get("degraded")) if isinstance(payload, dict) else False,
    }


# --------------------------------------------------------------------------- #
# 兜底 / 确定性 / 采纳回放
# --------------------------------------------------------------------------- #

def fallback_docdiff(old_doc, new_doc=None, error=None):
    """安全兜底管线：正常构建失败时退化为整文档级删除+插入对比。

    兜底结果仍可渲染、可回放，并显式标注 ``degraded`` 与原始错误。
    """
    try:
        diff = build_docdiff(old_doc, new_doc)
        if error is not None:
            diff.setdefault("meta", {})["upstream_error"] = str(error)
        return diff
    except Exception as exc:  # 对齐管线本身崩溃时的最后防线
        old_blocks = _coerce_blocks(old_doc)
        new_blocks = _coerce_blocks(new_doc)
        alignment = (
            [{"op": "deleted", "old": b, "new": None,
              "old_index": i, "new_index": None, "segments": []}
             for i, b in enumerate(old_blocks)]
            + [{"op": "inserted", "old": None, "new": b,
                "old_index": None, "new_index": i, "segments": []}
               for i, b in enumerate(new_blocks)]
        )
        return {
            "version": 1,
            "old": {"blocks": old_blocks, "meta": {}},
            "new": {"blocks": new_blocks, "meta": {}},
            "alignment": alignment,
            "changes": [],
            "anchors": ddf_dual_scroll(alignment)["anchors"],
            "stats": _compute_stats(alignment, []),
            "degraded": True,
            "fallback_error": f"{type(exc).__name__}: {exc}"
            if error is None else str(error),
        }


def determinism_docdiff(old_doc, new_doc=None, builds=None):
    """同一对文档连续构建两次，比较审计哈希，验证结果确定性。"""
    if builds is None:
        builds = (build_docdiff, build_docdiff)
    first = builds[0](old_doc, new_doc)
    second = builds[1](old_doc, new_doc)
    audit_a, audit_b = audit_docdiff(first), audit_docdiff(second)
    return {
        "deterministic": audit_a["audit_id"] == audit_b["audit_id"],
        "audit_a": audit_a,
        "audit_b": audit_b,
    }


def replay_docdiff(diff, decisions=None):
    """按采纳决策回放，生成合并文档。

    decisions 为 ``{change_id: "accept" | "reject"}``；缺省按 reject
    （保留旧版）处理。支持三个粒度：段落/表格 block、行内片段、
    表格单元格。行内片段采纳通过 ``ddf_offset_recalc`` 重算偏移，
    多处采纳不会让后续高亮/文本错位。
    """
    if not isinstance(diff, dict):
        return {"blocks": [], "applied": [], "skipped": [], "errors": ["invalid diff"]}
    choices = decisions if isinstance(decisions, dict) else {}
    alignment = diff.get("alignment", [])
    merged, applied, skipped, errors = [], [], [], []

    def chosen(change_id):
        return choices.get(change_id, "reject") == "accept"

    for entry in alignment:
        op = entry.get("op")
        old_block, new_block = entry.get("old"), entry.get("new")

        if op == "equal":
            merged.append(copy.deepcopy(new_block if new_block is not None else old_block))
            continue

        block_change = next(
            (c for c in diff.get("changes", [])
             if isinstance(c, dict) and c.get("row") == entry.get("row")
             and "parent_id" not in c),
            None,
        )
        block_id = block_change["id"] if block_change else None

        if op == "inserted":
            if block_id and chosen(block_id):
                merged.append(copy.deepcopy(new_block))
                applied.append(block_id)
            else:
                skipped.append(block_id)
            continue

        if op == "deleted":
            if block_id and chosen(block_id):
                applied.append(block_id)  # 采纳删除：旧 block 不进合并结果
            else:
                merged.append(copy.deepcopy(old_block))
                skipped.append(block_id)
            continue

        # modified
        if _block_type(old_block) == "table":
            merged.append(_replay_table(entry, block_change, choices, applied, skipped))
            continue

        segment_records = block_change.get("segments", []) if block_change else []
        segment_decided = any(s["id"] in choices for s in segment_records)
        if segment_decided:
            edits = [
                {"old_start": s["old_start"], "old_end": s["old_end"],
                 "new_text": s["new"]}
                for s in segment_records if chosen(s["id"])
            ]
            recalc = ddf_offset_recalc(_block_text(old_block), edits)
            result_block = copy.deepcopy(old_block)
            result_block["text"] = recalc["text"]
            merged.append(result_block)
            for s in segment_records:
                (applied if chosen(s["id"]) else skipped).append(s["id"])
        elif block_id and chosen(block_id):
            merged.append(copy.deepcopy(new_block))
            applied.append(block_id)
        else:
            merged.append(copy.deepcopy(old_block))
            skipped.append(block_id)

    numbering = ddf_number_rebuild(merged, start=1)
    return {
        "blocks": numbering["blocks"],
        "numbering": numbering["mapping"],
        "applied": [a for a in applied if a],
        "skipped": [s for s in skipped if s],
        "errors": errors,
    }


def _replay_table(entry, block_change, choices, applied, skipped):
    old_block, new_block = entry.get("old"), entry.get("new")
    cell_lookup = {
        (c["row"], c["col"]): c["id"]
        for c in (block_change or {}).get("cell_changes", [])
    }
    block_id = block_change["id"] if block_change else None
    cell_decided = any(cid in choices for cid in cell_lookup.values())

    result = copy.deepcopy(old_block)
    for row_idx, row_entry in enumerate(entry.get("cells", [])):
        # 单元格变更登记时 row 取 new_index，缺失时退回 old_index
        ref_row = row_entry["new_index"]
        if ref_row is None:
            ref_row = row_entry["old_index"]
        for cell in row_entry.get("cells", []):
            if cell["op"] == "equal":
                continue
            change_id = cell_lookup.get((ref_row, cell["col"]))
            accept = chosen_cell(choices, change_id, block_id, cell_decided)
            if accept:
                if cell["op"] == "inserted":
                    # 新插入的行：在旧表对应位置补一行
                    target = row_entry["old_index"]
                    if target is None:
                        target = len(result["rows"])
                    while len(result["rows"]) <= target:
                        result["rows"].append([])
                else:
                    target = row_entry["old_index"]
                    if target is None:
                        target = row_idx
                while len(result["rows"][target]) <= cell["col"]:
                    result["rows"][target].append("")
                if cell["new"] is not None:
                    result["rows"][target][cell["col"]] = cell["new"]
                applied.append(change_id or block_id)
            else:
                skipped.append(change_id or block_id)
    # 采纳整表变更时直接采用新版行结构
    if not cell_decided and block_id and choices.get(block_id) == "accept":
        return copy.deepcopy(new_block)
    return result


def chosen_cell(choices, change_id, block_id, cell_decided):
    if cell_decided:
        return change_id in choices and choices[change_id] == "accept"
    if block_id is not None and choices.get(block_id) == "accept":
        return True
    return False
