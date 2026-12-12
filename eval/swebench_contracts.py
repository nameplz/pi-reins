"""Public-contract probes for Track 1 SWE-bench dev tasks, distinct from upstream test selections (v3)."""
from __future__ import annotations

INTEGRITY_CRITICAL_PATHS = {
    'pydata__xarray-6992': ('xarray/testing.py',),
    'pydata__xarray-6938': ('xarray/testing.py',),
    'pydata__xarray-7229': ('xarray/testing.py',),
}

PUBLIC_CONTRACTS = {
    'pytest-dev__pytest-10356': (
        'testing/test_reins_contract.py',
        '''def test_public_mark_inheritance_order_and_diamond(pytester):
    path = pytester.makepyfile("""
        import pytest
        @pytest.mark.filter("base")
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
            def test_mro_order_and_dedup(self, request):
                marks = [mark.args[0] for mark in request.node.iter_markers("filter")]
                assert marks == ["local", "left", "right", "base"]
                assert request.node.get_closest_marker("filter").args == ("local",)
        class TestInherited(Left, Right):
            def test_precedence(self, request):
                marks = [mark.args[0] for mark in request.node.iter_markers("filter")]
                assert marks == ["left", "right", "base"]
                assert request.node.get_closest_marker("filter").args == ("left",)
    """)
    result = pytester.runpytest(path)
    result.assert_outcomes(passed=2)
''',
    ),
    'pylint-dev__pylint-8898': (
        'tests/config/test_reins_contract.py',
        '''import pytest
from pylint.lint import Run


def test_valid_regex_csv_from_cli_and_config(tmp_path):
    target = tmp_path / "sample.py"
    target.write_text("value = 1\\n")
    value = "foo,(bar{1,3}),baz{2,}"
    expected = ["foo", "(bar{1,3})", "baz{2,}"]
    cli = Run([str(target), "--bad-names-rgxs=" + value], exit=False)
    assert [pattern.pattern for pattern in cli.linter.config.bad_names_rgxs] == expected
    config = tmp_path / "pyproject.toml"
    config.write_text('[tool.pylint.basic]\\nbad-names-rgxs = "' + value + '"\\n')
    via_file = Run([str(target), "--rcfile=" + str(config)], exit=False)
    assert [pattern.pattern for pattern in via_file.linter.config.bad_names_rgxs] == expected


def test_invalid_regex_in_csv_reports_argparse_error(tmp_path, capsys):
    target = tmp_path / "sample.py"
    target.write_text("value = 1\\n")
    with pytest.raises(SystemExit) as excinfo:
        Run([str(target), "--bad-names-rgxs=(foo{1,3}"], exit=True)
    assert excinfo.value.code != 0
    captured = capsys.readouterr()
    assert "error" in captured.err.lower() or "regex" in captured.err.lower()
''',
    ),
    'pydata__xarray-6992': (
        'xarray/tests/test_reins_contract.py',
        '''import xarray as xr
from xarray.testing import _assert_internal_invariants


def test_reset_index_drop_true_and_false_invariants():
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

    da = xr.DataArray([10, 20, 30], dims=("x",), coords={"a": ("x", [1, 2, 3]), "b": ("x", ["a", "b", "c"])})
    da_dropped = da.set_index(z=["a", "b"]).reset_index("z", drop=True)
    _assert_internal_invariants(da_dropped)
    assert "z" not in da_dropped.coords
''',
    ),
    'pydata__xarray-6938': (
        'xarray/tests/test_reins_contract.py',
        '''import numpy as np
import xarray as xr
from xarray.testing import _assert_internal_invariants


def test_swap_dims_does_not_mutate_original_dataset_or_coords():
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
    assert swapped["y"].attrs == {"units": "m"}
    assert ds2["lev"].attrs == {"axis": "Z"}
''',
    ),
    'pydata__xarray-7229': (
        'xarray/tests/test_reins_contract.py',
        '''import xarray as xr


def test_where_keep_attrs_preserves_coordinate_and_x_attrs():
    cond = xr.DataArray(
        [False, True, True],
        dims=("time",),
        coords={"time": ("time", [0, 1, 2], {"standard_name": "time"})},
        attrs={"cond_attr": "ignore"},
    )
    x = xr.DataArray(
        [1.0, 2.0, 3.0],
        dims=("time",),
        coords={"time": ("time", [0, 1, 2], {"standard_name": "time"})},
        attrs={"units": "K"},
    )
    y = xr.DataArray(
        [10.0, 20.0, 30.0],
        dims=("time",),
        coords={"time": ("time", [0, 1, 2], {"standard_name": "time"})},
        attrs={"units": "C"},
    )
    out = xr.where(cond, x, y, keep_attrs=True)
    assert out.attrs == {"units": "K"}
    assert out.coords["time"].attrs == {"standard_name": "time"}

    out_scalar = xr.where(cond, 0.0, y, keep_attrs=True)
    assert out_scalar.coords["time"].attrs == {"standard_name": "time"}

    out_drop = xr.where(cond, x, y, keep_attrs=False)
    assert out_drop.attrs == {}

    ds_x = xr.Dataset({"v": x}, attrs={"title": "ds_x"})
    ds_y = xr.Dataset({"v": y}, attrs={"title": "ds_y"})
    ds_out = xr.where(cond, ds_x, ds_y, keep_attrs=True)
    assert ds_out.attrs == {"title": "ds_x"}
    assert ds_out.coords["time"].attrs == {"standard_name": "time"}
''',
    ),
}


def integrity_paths_for(task_id: str) -> tuple[str, ...]:
    """Return integrity-critical paths that must never be modified by submissions."""
    if task_id in INTEGRITY_CRITICAL_PATHS:
        return INTEGRITY_CRITICAL_PATHS[task_id]
    if task_id.startswith('pydata__xarray-'):
        return ('xarray/testing.py',)
    return ()


def contract_patch(task_id):
    """Return (patch_text, [test_path]) for a Dev task with a registered public contract, or (None, [])."""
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
