import pytest
import ai.docdiff as mod

CASES = [
    ("ddf_paragraph_align", (1,)),
    ("ddf_cell_compare", (1,)),
    ("ddf_offset_recalc", (1,)),
    ("ddf_number_rebuild", (1,)),
    ("ddf_row_mapping", (1,)),
    ("ddf_dual_scroll", (1,)),
    ("load_docdiff", (1,)),
    ("build_docdiff", (1,)),
    ("render_docdiff", (1,)),
    ("validate_docdiff", (1,)),
    ("metrics_docdiff", (1,)),
    ("audit_docdiff", (1,)),
    ("fallback_docdiff", (1,)),
    ("determinism_docdiff", (1,)),
    ("replay_docdiff", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
