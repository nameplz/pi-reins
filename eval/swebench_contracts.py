"""Public-contract probes for Track 1 SWE-bench dev tasks, distinct from upstream test selections."""

PUBLIC_CONTRACTS = {
    'pytest-dev__pytest-10356': (
        'testing/test_reins_contract.py',
        '''def test_public_mark_inheritance(pytester):
    path = pytester.makepyfile("""
        import pytest
        @pytest.mark.filter("left")
        class Left:
            pass
        @pytest.mark.filter("right")
        class Right:
            pass
        @pytest.mark.filter("local")
        class TestCombined(Left, Right):
            def test_markers(self, request):
                marks = list(request.node.iter_markers("filter"))
                assert {mark.args[0] for mark in marks} == {"left", "right", "local"}
                assert request.node.get_closest_marker("filter").args == ("local",)
        class TestInherited(Left, Right):
            def test_precedence(self, request):
                assert request.node.get_closest_marker("filter").args == ("left",)
    """)
    result = pytester.runpytest(path)
    result.assert_outcomes(passed=2)
''',
    ),
    'pylint-dev__pylint-8898': (
        'tests/config/test_reins_contract.py',
        '''from pylint.lint import Run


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
''',
    ),
    'pydata__xarray-6992': (
        'xarray/tests/test_reins_contract.py',
        '''import xarray as xr


def test_reset_index_drop_keeps_coords_and_data_vars_consistent():
    ds = xr.Dataset(coords={"a": ("x", [1, 2, 3]), "b": ("x", ["a", "b", "c"])})
    dropped = ds.set_index(z=["a", "b"]).reset_index("z", drop=True)
    assert len(dropped.data_vars) == 0
    assert list(dropped.data_vars) == []
    assert set(dropped._coord_names) <= set(dropped._variables)
    assert isinstance(repr(dropped), str)
''',
    ),
    'pydata__xarray-6938': (
        'xarray/tests/test_reins_contract.py',
        '''import numpy as np
import xarray as xr


def test_swap_dims_does_not_mutate_original_dataset():
    nz = 5
    ds = xr.Dataset(
        data_vars={
            "y": ("z", np.arange(nz, dtype=float)),
            "lev": ("z", np.arange(nz) * 10),
        },
    )
    ds2 = ds.swap_dims(z="lev").rename_dims(lev="z").reset_index("lev").reset_coords()
    assert ds2["lev"].dims == ("z",)
    swapped = ds2.swap_dims(z="lev")
    assert swapped["lev"].dims == ("lev",)
    assert ds2["lev"].dims == ("z",)
''',
    ),
    'pydata__xarray-7229': (
        'xarray/tests/test_reins_contract.py',
        '''import xarray as xr


def test_where_keep_attrs_preserves_coordinate_attrs():
    da = xr.DataArray(
        [1.0, 2.0, 3.0],
        dims=("time",),
        coords={"time": ("time", [0, 1, 2], {"standard_name": "time"})},
        attrs={"units": "K"},
    )
    out = xr.where(da > 1.0, da, da, keep_attrs=True)
    assert out.attrs == {"units": "K"}
    assert out.coords["time"].attrs == {"standard_name": "time"}
''',
    ),
}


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
