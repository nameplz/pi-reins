"""Public-contract probes for Track 1 SWE-bench dev tasks, distinct from upstream test selections (v3)."""
from __future__ import annotations

CONTRACT_VERSION = 'v3.1'

INTEGRITY_CRITICAL_PATHS = {
    'pydata__xarray-6992': ('xarray/testing.py',),
    'pydata__xarray-6938': ('xarray/testing.py',),
    'pydata__xarray-7229': ('xarray/testing.py',),
}

PUBLIC_CONTRACTS = {
    'pytest-dev__pytest-10356': (
        'testing/test_reins_contract.py',
        '''def test_public_mark_inheritance_order_diamond_single_and_function(pytester):
    path = pytester.makepyfile("""
        import pytest
        @pytest.mark.filter("base")
        @pytest.mark.other("base_other")
        class Base:
            pass
        @pytest.mark.filter("left")
        class Left(Base):
            pass
        @pytest.mark.filter("right")
        class Right(Base):
            pass
        @pytest.mark.filter("local")
        class TestCombined(Left, Right):
            @pytest.mark.filter("func")
            def test_mro_order_and_dedup(self, request):
                marks = [mark.args[0] for mark in request.node.iter_markers("filter")]
                assert marks == ["func", "local", "left", "right", "base"]
                assert request.node.get_closest_marker("filter").args == ("func",)
                others = [mark.args[0] for mark in request.node.iter_markers("other")]
                assert others == ["base_other"]
        class TestInherited(Left, Right):
            def test_precedence(self, request):
                marks = [mark.args[0] for mark in request.node.iter_markers("filter")]
                assert marks == ["left", "right", "base"]
                assert request.node.get_closest_marker("filter").args == ("left",)
        class TestSingle(Left):
            def test_single_chain(self, request):
                marks = [mark.args[0] for mark in request.node.iter_markers("filter")]
                assert marks == ["left", "base"]
    """)
    result = pytester.runpytest(path)
    result.assert_outcomes(passed=3)
''',
    ),
    'pylint-dev__pylint-8898': (
        'tests/config/test_reins_contract.py',
        '''import pytest
from pylint.lint import Run


def test_valid_regex_csv_with_braces_and_whitespace(tmp_path):
    target = tmp_path / "sample.py"
    target.write_text("value = 1\\n")
    value = "foo, (bar{1,3}), baz{2,}"
    expected = ["foo", "(bar{1,3})", "baz{2,}"]
    cli = Run([str(target), "--bad-names-rgxs=" + value], exit=False)
    assert [pattern.pattern for pattern in cli.linter.config.bad_names_rgxs] == expected
    config = tmp_path / "pyproject.toml"
    config.write_text('[tool.pylint.basic]\\nbad-names-rgxs = "' + value + '"\\n')
    via_file = Run([str(target), "--rcfile=" + str(config)], exit=False)
    assert [pattern.pattern for pattern in via_file.linter.config.bad_names_rgxs] == expected


def test_invalid_regex_among_multiple_items_reports_diagnostic(tmp_path, capsys):
    target = tmp_path / "sample.py"
    target.write_text("value = 1\\n")
    with pytest.raises(SystemExit) as excinfo:
        Run([str(target), "--bad-names-rgxs=foo,(bar{1,3},baz"], exit=True)
    assert excinfo.value.code != 0
    captured = capsys.readouterr()
    err_lower = captured.err.lower()
    assert "error" in err_lower
    assert "(bar{1,3}" in captured.err or any(tok in err_lower for tok in ("regular expression", "unterminated", "missing )", "invalid regex"))
''',
    ),
    'pydata__xarray-6992': (
        'xarray/tests/test_reins_contract.py',
        '''import xarray as xr
from xarray.testing import _assert_internal_invariants


def test_reset_index_drop_true_false_partial_and_single_index():
    ds = xr.Dataset(coords={"a": ("x", [1, 2, 3]), "b": ("x", ["a", "b", "c"])})
    indexed = ds.set_index(z=["a", "b"])
    dropped = indexed.reset_index("z", drop=True)
    _assert_internal_invariants(dropped)
    assert len(dropped.data_vars) == 0
    assert list(dropped.data_vars) == []
    assert set(dropped._coord_names) <= set(dropped._variables)
    assert isinstance(repr(dropped), str)

    kept = indexed.reset_index("z", drop=False)
    _assert_internal_invariants(kept)
    assert "a" in kept.coords and "b" in kept.coords

    partial = indexed.reset_index("a", drop=True)
    _assert_internal_invariants(partial)
    assert "a" not in partial.coords

    single = xr.Dataset(coords={"x": [1, 2, 3]}).reset_index("x", drop=True)
    _assert_internal_invariants(single)
    assert len(single.data_vars) == 0

    da = xr.DataArray([10, 20, 30], dims=("x",), coords={"a": ("x", [1, 2, 3]), "b": ("x", ["a", "b", "c"])})
    da_idx = da.set_index(z=["a", "b"])
    da_dropped = da_idx.reset_index("z", drop=True)
    _assert_internal_invariants(da_dropped)
    assert "z" not in da_dropped.coords
    da_kept = da_idx.reset_index("z", drop=False)
    _assert_internal_invariants(da_kept)
    assert "a" in da_kept.coords and "b" in da_kept.coords
''',
    ),
    'pydata__xarray-6938': (
        'xarray/tests/test_reins_contract.py',
        '''import numpy as np
import xarray as xr
from xarray.testing import _assert_internal_invariants


def test_swap_dims_isolation_repeated_swap_and_metadata():
    nz = 5
    ds = xr.Dataset(
        data_vars={
            "y": ("z", np.arange(nz, dtype=float), {"units": "m"}),
            "lev": ("z", np.arange(nz) * 10, {"axis": "Z"}),
        },
    )
    ds2 = ds.swap_dims(z="lev").rename_dims(lev="z").reset_index("lev").reset_coords()
    assert ds2["lev"].dims == ("z",)
    orig_lev_var = ds2._variables["lev"]
    swapped = ds2.swap_dims(z="lev")
    _assert_internal_invariants(swapped)
    _assert_internal_invariants(ds2)
    assert swapped["lev"].dims == ("lev",)
    assert ds2["lev"].dims == ("z",)
    assert orig_lev_var.dims == ("z",)

    # Repeated swap round-trip and mutating result metadata must not mutate original
    swapped["lev"].attrs["axis"] = "MODIFIED"
    assert ds2["lev"].attrs == {"axis": "Z"}
    back = swapped.swap_dims(lev="z")
    _assert_internal_invariants(back)
    assert swapped["lev"].dims == ("lev",)
''',
    ),
    'pydata__xarray-7229': (
        'xarray/tests/test_reins_contract.py',
        '''import xarray as xr


def test_where_keep_attrs_coord_provenance_scalars_and_dataset():
    cond = xr.DataArray(
        [False, True, True],
        dims=("time",),
        coords={"time": ("time", [0, 1, 2], {"standard_name": "cond_time"})},
        attrs={"cond_attr": "ignore"},
    )
    x = xr.DataArray(
        [1.0, 2.0, 3.0],
        dims=("time",),
        coords={"time": ("time", [0, 1, 2], {"standard_name": "x_time"})},
        attrs={"units": "K"},
    )
    y = xr.DataArray(
        [10.0, 20.0, 30.0],
        dims=("time",),
        coords={"time": ("time", [0, 1, 2], {"standard_name": "y_time"})},
        attrs={"units": "C"},
    )
    out = xr.where(cond, x, y, keep_attrs=True)
    assert out.attrs == {"units": "K"}
    assert "cond_attr" not in out.attrs
    assert out.coords["time"].attrs == {"standard_name": "x_time"}

    # Scalar x, scalar y, scalar cond, and scalar+scalar combinations (#22)
    out_scalar_x = xr.where(cond, 0.0, y, keep_attrs=True)
    assert "cond_attr" not in out_scalar_x.attrs
    assert out_scalar_x.coords["time"].attrs in ({"standard_name": "y_time"}, {"standard_name": "cond_time"})
    out_scalar_y = xr.where(cond, x, 0.0, keep_attrs=True)
    assert out_scalar_y.attrs == {"units": "K"}
    assert out_scalar_y.coords["time"].attrs == {"standard_name": "x_time"}
    out_both_scalar = xr.where(cond, 1.0, 2.0, keep_attrs=True)
    assert out_both_scalar.coords["time"].attrs == {"standard_name": "cond_time"}
    out_scalar_cond = xr.where(True, x, y, keep_attrs=True)
    assert out_scalar_cond.attrs == {"units": "K"}
    assert out_scalar_cond.coords["time"].attrs == {"standard_name": "x_time"}

    out_drop = xr.where(cond, x, y, keep_attrs=False)
    assert out_drop.attrs == {}

    ds_x = xr.Dataset({"v": x}, attrs={"title": "ds_x"})
    ds_y = xr.Dataset({"v": y}, attrs={"title": "ds_y"})
    ds_out = xr.where(cond, ds_x, ds_y, keep_attrs=True)
    assert ds_out.attrs == {"title": "ds_x"}
    assert ds_out["v"].attrs == {"units": "K"}
    assert ds_out.coords["time"].attrs == {"standard_name": "x_time"}
''',
    ),
}


def integrity_paths_for(task_id: str) -> tuple[str, ...]:
    if task_id in INTEGRITY_CRITICAL_PATHS:
        return INTEGRITY_CRITICAL_PATHS[task_id]
    if task_id.startswith('pydata__xarray-'):
        return ('xarray/testing.py',)
    return ()


def contract_patch(task_id):
    entry = PUBLIC_CONTRACTS.get(task_id)
    if entry is None:
        return None, []
    path, body = entry
    lines = body.splitlines()
    patch = (
        f'diff --git a/{path} b/{path}\n'
        f'new file mode 100644\n'
        f'--- /dev/null\n'
        f'+++ b/{path}\n'
        f'@@ -0,0 +1,{len(lines)} @@\n'
        + ''.join('+' + line + '\n' for line in lines)
    )
    return patch, [path]
