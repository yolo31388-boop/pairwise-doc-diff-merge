# pairwise-doc-diff-merge

## 领域

应用开发

## 主题

文档版本对比与改动采纳

## 说明

对齐按段落、表格按单元格、采纳按偏移。

## 六个缺陷与对应原语

| 用户反馈 | 修复函数 | 做法 |
| --- | --- | --- |
| 整段标删除再加一遍 | `ddf_paragraph_align` | LCS 对齐 block 序列，同位置未匹配块配对为 `modified` 并给字符级 `segments`，不再退化成 delete+insert |
| 改一个数字整表判变更 | `ddf_cell_compare` | 行先 LCS 对齐，再逐单元格比对，只登记真正变化的格子 |
| 采纳后高亮整体错位 | `ddf_offset_recalc` | 编辑按偏移排序后顺序应用，累计 `delta` 重算每处在新文本中的 `new_start/new_end` |
| 插段后编号对不上 | `ddf_number_rebuild` | 只重写编号 token、保留分隔符与正文，按出现顺序连续重建，无编号段落和表格不打断计数 |
| 筛选后行号全乱 | `ddf_row_mapping` | 过滤结果始终携带两侧原始下标 `old_index/new_index`，展示行号与原文档行号分离 |
| 双边滚动错位 | `ddf_dual_scroll` | 每条对齐记录生成双侧锚点（top/height），一侧滚动位置映射到对侧锚点并按视口夹紧 |

## 数据模型

- 文档：`{"blocks": [...]}`，block 为段落 `{"type":"paragraph","text"}` 或表格 `{"type":"table","rows":[[...]]}`
- 对齐记录：`{op: equal/modified/inserted/deleted, old, new, old_index, new_index, segments/cells}`
- 变更 ID：block 级 `c0001`，行内片段 `c0001:s0`，表格单元格 `c0001:r1c1`

## 目录

- `ai/__init__.py`
- `ai/docdiff.py`：6 个 `ddf_*` 原语 + 9 个管线函数（加载/构建/渲染/校验/指标/审计/兜底/确定性/回放）
- `tests/test_docdiff.py`：15 个契约用例（每个函数单参可调用）
- `tests/test_behavior.py`：六个缺陷修复的行为用例与端到端管线用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

当前状态：38 个用例全部通过。
