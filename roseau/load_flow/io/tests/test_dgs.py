import copy
import json
import warnings

import numpy as np
import numpy.testing as npt
import pandas as pd
import pytest

from roseau.load_flow.exceptions import RoseauLoadFlowException, RoseauLoadFlowExceptionCode
from roseau.load_flow.io.dgs.constants import GENERAL_LOAD_INPUT_MODE
from roseau.load_flow.io.dgs.lines import typ_lne_to_lp
from roseau.load_flow.io.dgs.loads import compute_3phase_load_powers, compute_q
from roseau.load_flow.io.dgs.utils import DGSTable, read_dgs_table
from roseau.load_flow.models import Line
from roseau.load_flow.network import ElectricalNetwork
from roseau.load_flow.typing import Id


def test_from_dgs(dgs_network_path):
    # Read DGS
    with warnings.catch_warnings():
        if dgs_network_path.stem == "Line_Without_Type":
            warnings.filterwarnings("ignore", message=r".*is missing line types", category=UserWarning)
        en = ElectricalNetwork.from_dgs_file(dgs_network_path)
        # Also make sure use_name_as_id=True works
        en2 = ElectricalNetwork.from_dgs_file(dgs_network_path, use_name_as_id=True)
    assert len(en2.buses) == len(en.buses)
    assert len(en2.lines) == len(en.lines)
    assert len(en2.loads) == len(en.loads)
    assert len(en2.sources) == len(en.sources)
    assert len(en2.transformers) == len(en.transformers)
    assert len(en2.switches) == len(en.switches)
    assert len(en2.potential_refs) == len(en.potential_refs)
    assert len(en2.grounds) == len(en.grounds)
    assert len(en2.ground_connections) == len(en.ground_connections)

    # Check the validity of the network
    en._check_validity(constructed=False)

    pref_ids = set(en.potential_refs)
    source_id = next(iter(en.sources))

    # Check that if there is a ground, it is always used as potential ref
    if "pref (ground)" in pref_ids:
        assert en.grounds
    else:
        assert not en.grounds

    # Check the created potential refs
    match dgs_network_path.stem:
        case "MV_LV_Transformer_LV_grid" | "MV_LV_Transformer_unbalanced" | "MV_LV_Transformer" | "Full_Example":
            # MV/LV networks => ground on the LV side and no ground on the MV side
            assert pref_ids == {"pref (ground)", f"pref (source '{source_id}')"}, pref_ids
        case "MV_Network" | "Switch":
            # MV network: no neutral conductor (and no lines shunt here) => no ground
            assert pref_ids == {f"pref (source '{source_id}')"}, pref_ids
        case _:
            # All other test networks have lines with shunt => ground
            assert pref_ids == {"pref (ground)"}, pref_ids

    if dgs_network_path.stem == "Full_Example":
        assert list(en.ground_connections) == ["gc (bus '11')"]  # Always the first bus with a neutral


def test_from_dgs_no_line_type(dgs_special_networks_dir):
    path = dgs_special_networks_dir / "Line_Without_Type.json"

    dgs_json = json.loads(path.read_bytes())
    assert "ElmLne" in dgs_json
    assert "TypLne" not in dgs_json
    dgs_json["ElmLne"]["Attributes"].insert(0, "maxload")
    dgs_json["ElmLne"]["Values"][0].insert(0, 80.0)
    elm_lne = pd.DataFrame(data=dgs_json["ElmLne"]["Values"], columns=dgs_json["ElmLne"]["Attributes"]).set_index("FID")

    expected_msg = (
        r"The network contains lines but it is missing line types \(TypLne\)\. "
        r"Please copy all line types from the library to the project before "
        r"exporting otherwise a LineParameter object will be created for each line."
    )
    with pytest.warns(UserWarning, match=expected_msg):
        en = ElectricalNetwork.from_dgs_dict(dgs_json)
    en._check_validity(constructed=False)

    assert len(en.lines) == 1
    assert len(en.transformers) == 0
    assert len(en.switches) == 0
    line_id = elm_lne.index[0]
    line = en.lines[line_id]
    assert isinstance(line, Line)
    assert line.parameters.id == f"line {line.id!r}"
    assert line.length.m == elm_lne.at[line.id, "dline"]
    assert line.length.m == 10
    assert line.max_loading.m == 0.8
    # Test impedances with line length taken into account
    zs, zm = line.z_line.m[0, :2]  # series and mutual components
    r0, r1 = elm_lne.at[line_id, "R0"], elm_lne.at[line_id, "R1"]
    x0, x1 = elm_lne.at[line_id, "X0"], elm_lne.at[line_id, "X1"]
    npt.assert_allclose(zs.real, (r0 + 2 * r1) / 3)
    npt.assert_allclose(zs.imag, (x0 + 2 * x1) / 3)
    npt.assert_allclose(zm.real, (r0 - r1) / 3)
    npt.assert_allclose(zm.imag, (x0 - x1) / 3)
    npt.assert_allclose(line.parameters.z_line.m, line.z_line.m / line.length.m)


def test_dgs_missing_required_data(dgs_networks_dir):
    data = json.loads((dgs_networks_dir / "MV_LV_Transformer.json").read_text())
    data["TypTr2"]["Attributes"][data["TypTr2"]["Attributes"].index("curmg")] = "other"
    with pytest.raises(RoseauLoadFlowException) as e:
        ElectricalNetwork.from_dgs_dict(data)
    assert e.value.code == RoseauLoadFlowExceptionCode.DGS_MISSING_REQUIRED_DATA
    assert e.value.msg == "The 'TypTr2' table of the DGS data is missing the required attribute 'curmg'."

    del data["ElmXnet"]
    with pytest.raises(RoseauLoadFlowException) as e:
        ElectricalNetwork.from_dgs_dict(data)
    assert e.value.code == RoseauLoadFlowExceptionCode.DGS_MISSING_REQUIRED_DATA
    assert e.value.msg == "The DGS data is missing the required table 'ElmXnet'."


def test_dgs_general_load_input_modes(dgs_special_networks_dir):
    path = dgs_special_networks_dir / "General_Load.json"
    data = json.loads(path.read_bytes())
    first_row = next(iter(read_dgs_table(data, "ElmLod").values()))
    assert first_row["mode_inp"] == "DEF"
    expected_powers = compute_3phase_load_powers(first_row, i_sym=0, factor=1, load_type="General")
    for mode_inp in GENERAL_LOAD_INPUT_MODE:
        first_row["mode_inp"] = mode_inp
        try:
            powers = compute_3phase_load_powers(first_row, i_sym=0, factor=1, load_type="General")
        except NotImplementedError:
            continue
        npt.assert_allclose(powers, expected_powers, atol=1e-5, err_msg=f"Input Mode: {mode_inp!r}")


def test_dgs_reactive_power():
    assert compute_q(s=5, p=-3, pf_recap=0) == -4  # Q follows the sign of P
    assert compute_q(s=5, p=0, pf_recap=0) == 5  # Purely reactive load
    assert compute_q(s=9.99999, p=10, pf_recap=0) == 0  # S slightly lower than P because of rounding


@pytest.mark.parametrize(("tap_side", "nntap0", "expected_tap"), ((0, 0, 1 / 1.05), (1, 0, 1.05), (1, 1, 1.025)))
def test_dgs_transformer_tap(dgs_networks_dir, tap_side, nntap0, expected_tap):
    data = json.loads((dgs_networks_dir / "MV_LV_Transformer.json").read_text())
    typ_tr2, elm_tr2 = data["TypTr2"], data["ElmTr2"]
    for name, value in {"dutap": 2.5, "tap_side": tap_side, "nntap0": nntap0}.items():
        typ_tr2["Values"][0][typ_tr2["Attributes"].index(name)] = value
    elm_tr2["Values"][0][elm_tr2["Attributes"].index("nntap")] = 2
    (transformer,) = ElectricalNetwork.from_dgs_dict(data).transformers.values()
    npt.assert_allclose(transformer.tap, expected_tap)


def test_dgs_switches(dgs_special_networks_dir, tmp_path):
    path = dgs_special_networks_dir / "Switch.json"
    good_json = json.loads(path.read_bytes())

    with warnings.catch_warnings(action="error"):  # Make sure there is no warning
        en = ElectricalNetwork.from_dgs_file(path)

    assert len(en.switches) == 1
    switch = next(iter(en.switches.values()))
    assert switch.phases == "abc"
    assert switch.closed

    source = next(iter(en.sources.values()))
    load = next(iter(en.loads.values()))
    assert switch.bus1 is source.bus
    assert switch.bus2 is load.bus

    bad_path = tmp_path / "Bad_Switch.json"

    # Error on wrong nphase
    bad_json = copy.deepcopy(good_json)
    bad_json["ElmCoup"]["Values"][0][bad_json["ElmCoup"]["Attributes"].index("nphase")] = 2
    bad_path.write_text(json.dumps(bad_json))
    with pytest.raises(RoseauLoadFlowException) as e:
        ElectricalNetwork.from_dgs_file(bad_path)
    assert e.value.code == RoseauLoadFlowExceptionCode.DGS_BAD_PHASE_NUMBER
    assert e.value.msg == "nphase=2 for switch '2' is not supported. Only 3-phase switches are currently supported."

    # Parse open switch
    switch_attrs = good_json["ElmCoup"]["Attributes"]
    new_switch = good_json["ElmCoup"]["Values"][0].copy()
    new_switch[switch_attrs.index("FID")] = "1000"
    new_switch[switch_attrs.index("loc_name")] = "Open Switch"
    assert new_switch[switch_attrs.index("on_off")] == 1
    new_switch[switch_attrs.index("on_off")] = 0  # Open the switch
    open_switch_json = copy.deepcopy(good_json)
    open_switch_json["ElmCoup"]["Values"].append(new_switch)
    open_switch_path = tmp_path / "Open_Switch.json"
    open_switch_path.write_text(json.dumps(open_switch_json))
    en2 = ElectricalNetwork.from_dgs_file(open_switch_path)
    assert len(en2.switches) == 2
    open_switch = en2.switches["1000"]
    assert not open_switch.closed


def _fid_to_name(data: dict, table_name: str) -> dict[Id, str]:
    return {fid: row["loc_name"] for fid, row in read_dgs_table(data, table_name).items()}


def _make_typ_lne(fid: str, **attrs) -> DGSTable:
    return read_dgs_table(
        {"TypLne": {"Attributes": ["FID", *attrs.keys()], "Values": [[fid, *attrs.values()]]}}, "TypLne"
    )


def test_generate_typ_lne_errors(monkeypatch):
    # Small number of conductor (not in (3, 4)
    typ_line = _make_typ_lne("1", loc_name="lt1", nneutral=0, nlnph=1)
    with pytest.raises(RoseauLoadFlowException) as e:
        typ_lne_to_lp(typ_lne=typ_line, line_params={})
    assert e.value.msg == (
        "The number of phases (1) of line type with FID='1' and loc_name='lt1' cannot be handled, it should be 3 or 4."
    )
    assert e.value.code == RoseauLoadFlowExceptionCode.DGS_BAD_PHASE_NUMBER

    # Too large impedance/shunt admittance matrices generated
    typ_line = _make_typ_lne(
        "2",
        loc_name="lt2",
        nneutral=0,
        nlnph=3,
        cohl_=0,
        mlei="Cu",
        imiso=0,
        rline=0.188,
        xline=0.3283,
        lline=1.045011,
        rline0=0.188,
        xline0=0.3283,
        lline0=1.045011,
        rnline=0,
        xnline=0,
        lnline=0,
        rpnline=0,
        xpnline=0,
        lpnline=0,
        gline0=0,
        bline0=0,
        gline=0,
        bline=0,
    )

    def _sym_to_zy_good(*args, **kwargs):
        return np.diag(np.array([1, 2, 3, 4, 5], dtype=complex)), np.diag(np.array([1, 2, 3, 4, 5], dtype=complex))

    with monkeypatch.context() as m:
        m.setattr("roseau.load_flow.io.dgs.lines.LineParameters._sym_to_zy", _sym_to_zy_good)
        line_params = {}
        typ_lne_to_lp(typ_lne=typ_line, line_params=line_params)
    npt.assert_allclose(line_params["2"].z_line.m, np.diag(np.array([1, 2, 3], dtype=complex)))
    npt.assert_allclose(line_params["2"].y_shunt.m, np.diag(np.array([1, 2, 3], dtype=complex)))

    # Too small matrices
    def _sym_to_zy_bad(*args, **kwargs):
        return np.eye(N=2, dtype=complex), np.eye(N=2, dtype=complex)

    with monkeypatch.context() as m:
        m.setattr("roseau.load_flow.io.dgs.lines.LineParameters._sym_to_zy", _sym_to_zy_bad)
        with pytest.raises(RoseauLoadFlowException) as e:
            typ_lne_to_lp(typ_lne=typ_line, line_params={})
        assert e.value.msg == (
            "A 3x3 impedance matrix was expected for the line type with FID='2' and loc_name='lt2' but a 2x2 matrix was generated."
        )
        assert e.value.code == RoseauLoadFlowExceptionCode.DGS_BAD_PHASE_NUMBER


def test_use_name_as_id(dgs_networks_dir, tmp_path):
    dgs_path = dgs_networks_dir / "Full_Example.json"
    dgs_data = json.loads(dgs_path.read_bytes())
    en_fid = ElectricalNetwork.from_dgs_file(dgs_path, use_name_as_id=False)
    en_name = ElectricalNetwork.from_dgs_file(dgs_path, use_name_as_id=True)

    elm_term = _fid_to_name(dgs_data, "ElmTerm")
    typ_lne = _fid_to_name(dgs_data, "TypLne")
    typ_tr2 = _fid_to_name(dgs_data, "TypTr2")

    lp_fid = {line.parameters.id: line.parameters for line in en_fid.lines.values()}
    lp_name = {line.parameters.id: line.parameters for line in en_name.lines.values()}
    tp_fid = {tr.parameters.id: tr.parameters for tr in en_fid.transformers.values()}
    tp_name = {tr.parameters.id: tr.parameters for tr in en_name.transformers.values()}

    # Basic checks for buses and types
    for bus_fid in en_fid.buses:
        assert elm_term[bus_fid] in en_name.buses
    for typ_lne_fid in lp_fid:
        assert typ_lne[typ_lne_fid] in lp_name
    for typ_tr2_fid in tp_fid:
        assert typ_tr2[typ_tr2_fid] in tp_name

    # Check that elements are assigned the correct buses and types
    elm_lne = _fid_to_name(dgs_data, "ElmLne")
    for line_fid in en_fid.lines.values():
        line_name = en_name.lines[elm_lne[line_fid.id]]
        assert line_name.parameters.id == typ_lne[line_fid.parameters.id]
        assert line_name.bus1.id == elm_term[line_fid.bus1.id]
        assert line_name.bus2.id == elm_term[line_fid.bus2.id]
    elm_tr2 = _fid_to_name(dgs_data, "ElmTr2")
    for tr_fid in en_fid.transformers.values():
        tr_name = en_name.transformers[elm_tr2[tr_fid.id]]
        assert tr_name.parameters.id == typ_tr2[tr_fid.parameters.id]
        assert tr_name.bus_hv.id == elm_term[tr_fid.bus_hv.id]
        assert tr_name.bus_lv.id == elm_term[tr_fid.bus_lv.id]
    elm_lod = (
        _fid_to_name(dgs_data, "ElmLodLV") | _fid_to_name(dgs_data, "ElmLodmv") | _fid_to_name(dgs_data, "ElmPvsys")
    )
    for load_fid in en_fid.loads.values():
        load_name = en_name.loads[elm_lod[load_fid.id]]
        assert load_name.bus.id == elm_term[load_fid.bus.id]
    elm_xnet = _fid_to_name(dgs_data, "ElmXnet")
    for source_fid in en_fid.sources.values():
        source_name = en_name.sources[elm_xnet[source_fid.id]]
        assert source_name.bus.id == elm_term[source_fid.bus.id]

    # Duplicate bus ID
    dgs_data = json.loads(dgs_path.read_bytes())
    bus_name_index = dgs_data["ElmTerm"]["Attributes"].index("loc_name")
    for bus in dgs_data["ElmTerm"]["Values"][:2]:
        bus[bus_name_index] = "Duplicate Bus"
    bad_path = tmp_path / "Bad_Duplicate_Bus.json"
    bad_path.write_text(json.dumps(dgs_data))
    with pytest.raises(RoseauLoadFlowException) as e:
        ElectricalNetwork.from_dgs_file(bad_path, use_name_as_id=True)
    assert e.value.code == RoseauLoadFlowExceptionCode.DGS_NON_UNIQUE_NAME
    assert e.value.msg == "ElmTerm has non-unique loc_name values, cannot use them as IDs."

    # Duplicate line ID
    dgs_data = json.loads(dgs_path.read_bytes())
    line_name_index = dgs_data["ElmLne"]["Attributes"].index("loc_name")
    for line in dgs_data["ElmLne"]["Values"]:
        line[line_name_index] = "Duplicate Line"
    bad_path = tmp_path / "Bad_Duplicate_Line.json"
    bad_path.write_text(json.dumps(dgs_data))
    with pytest.raises(RoseauLoadFlowException) as e:
        ElectricalNetwork.from_dgs_file(bad_path, use_name_as_id=True)
    assert e.value.code == RoseauLoadFlowExceptionCode.DGS_NON_UNIQUE_NAME
    assert e.value.msg == "ElmLne has non-unique loc_name values, cannot use them as IDs."


@pytest.mark.parametrize(
    ("iintgnd", "cgnd", "floating_neutral", "earthed_element"),
    (
        pytest.param(1, 0, False, "Bus", id="connected-earthed"),
        pytest.param(1, 1, False, None, id="connected-not-earthed"),
        pytest.param(0, 0, True, "VoltageSource", id="separate-earthed"),
        pytest.param(0, 1, True, None, id="separate-not-earthed"),
    ),
)
def test_dgs_external_grid_star_point(dgs_networks_dir, iintgnd, cgnd, floating_neutral, earthed_element):
    data = json.loads((dgs_networks_dir / "LV_Line.json").read_text())
    xnet = data["ElmXnet"]
    xnet["Attributes"].extend(("cgnd", "phiini"))
    iintgnd_index = xnet["Attributes"].index("iintgnd")
    for values in xnet["Values"]:
        values[iintgnd_index] = iintgnd
        values.extend((cgnd, 30))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        en = ElectricalNetwork.from_dgs_dict(data, use_name_as_id=True)
    source = en.sources["LV source"]
    assert source.has_floating_neutral is floating_neutral
    npt.assert_allclose(np.angle(source.voltages.m, deg=True), [30, -90, 150])
    earthed = [
        type(gc.element).__name__
        for gc in en.ground_connections.values()
        if gc.element is source or gc.element is source.bus
    ]
    assert earthed == ([earthed_element] if earthed_element else [])


def test_dgs_transformer_zero_sequence(dgs_networks_dir):
    data = json.loads((dgs_networks_dir / "MV_LV_Transformer.json").read_text())
    table = data["TypTr2"]
    values = dict(zip(table["Attributes"], table["Values"][0], strict=True))
    values |= {"tr2cn_h": "Y", "nt2ag": 0, "strn": 0.1, "utrn_h": 20, "utrn_l": 0.4}
    values |= {"uk0tr": 5, "ur0tr": 3, "zx0hl_n": 10, "rtox0_n": 0.75}

    def import_parameters(values):
        data["TypTr2"] = {"Attributes": list(values), "Values": [list(values.values())]}
        (tr,) = ElectricalNetwork.from_dgs_dict(data).transformers.values()
        return tr.parameters

    tp = import_parameters(values)
    npt.assert_allclose(tp.z20.m, (0.03 + 0.04j) * 400**2 / 100e3)
    npt.assert_allclose(tp.ym0.m, 1 / ((0.3 + 0.4j) * 20e3**2 / 100e3))

    # The magnetizing impedance is neglected with a delta winding
    tp = import_parameters(values | {"tr2cn_h": "D", "nt2ag": 11})
    npt.assert_allclose(tp.z20.m, (0.03 + 0.04j) * 400**2 / 100e3)
    assert tp.ym0 == tp.ym

    # Unless the type was exported by RLFS, which stores extra data in the description
    desc = '--roseau-load-flow-data--{"core": "five-limb", "range": "Vegeta"}'
    tp = import_parameters(values | {"tr2cn_h": "D", "nt2ag": 11, "manuf": "Roseau", "desc:0": desc})
    npt.assert_allclose(tp.ym0.m, 1 / (3 * (0.3 + 0.4j) * 20e3**2 / 100e3))
    assert tp.core == "five-limb"
    assert tp.manufacturer == "Roseau"
    assert tp.range == "Vegeta"

    # Undefined values
    tp = import_parameters(values | {"uk0tr": 0, "ur0tr": 0})
    assert tp.z20 == tp.z2
    assert tp.core == "three-limb"
    npt.assert_allclose(tp.ym0.m, 1 / (0.5j * 20e3**2 / 100e3))

    tp = import_parameters(values | {"uk0tr": None, "ur0tr": None, "zx0hl_n": None, "rtox0_n": None})
    assert tp.z20 == tp.z2
    assert tp.core == "three-limb"

    # Optional columns
    tp = import_parameters({k: v for k, v in values.items() if k not in {"uk0tr", "ur0tr", "zx0hl_n", "rtox0_n"}})
    assert tp.z20 == tp.z2
    assert tp.core == "three-limb"
    npt.assert_allclose(tp.ym0.m, 1 / (0.5j * 20e3**2 / 100e3))


def test_dgs_regulator_shapes_and_earthing(dgs_regulators_networks_dir):
    def read(name: str) -> ElectricalNetwork:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return ElectricalNetwork.from_dgs_file(
                dgs_regulators_networks_dir / "multi" / f"{name}.json", use_name_as_id=True
            )

    # Star: phases "abcn", wye connection
    en = read("Star_3x1_103")
    regulator = en.regulators["Step-Voltage Regulator"]
    assert regulator.phases == "abcn"
    assert regulator.parameters.config == "wye"
    assert regulator.u_ref.m == 1.03
    assert regulator.parameters.id == "Step-Voltage Regulator Type"
    np.testing.assert_allclose(regulator.parameters.sn.m, np.sqrt(3) * 20e3 * 300, rtol=1e-6)  # Un is rounded
    np.testing.assert_allclose(regulator.parameters.un.m, 20e3, rtol=1e-6)
    assert regulator.parameters.u_range == 0.1
    assert {(bus.min_voltage_level.m, bus.max_voltage_level.m) for bus in en.buses.values()} == {(0, 1.05)}

    # Closed deltas
    en = read("Closed_Delta_Lagging_103")
    regulator = en.regulators["Step-Voltage Regulator"]
    assert regulator.phases == "abc"
    assert regulator.parameters.config == "closed-delta"
    assert not en.ground_connections  # Three-wire network

    # A leading closed delta is read as a lagging one
    with pytest.warns(UserWarning, match=r"leading closed delta, which is not supported"):
        en = ElectricalNetwork.from_dgs_file(
            dgs_regulators_networks_dir / "multi" / "Closed_Delta_Leading_103.json", use_name_as_id=True
        )
    assert en.regulators["Step-Voltage Regulator"].parameters.config == "closed-delta"

    # `iintgnd = 1`: the external grid earths the neutral of its bus, the regulator its own
    # source-side neutral
    en = read("Star_3x1_103_Unbalanced")
    earthed = sorted((gc.element.id, gc.phase) for gc in en.ground_connections.values())
    assert earthed == [("Terminal1", "n"), ("Terminal2", "n")]

    # `iintgnd = 0`: the external grid earths its own floating neutral, the neutral of its bus is
    # only earthed by the regulator
    en = read("Star_3x1_103_Unbalanced_Separate_Star_Point")
    source = en.sources["External Grid"]
    assert source.has_floating_neutral
    earthed = sorted((type(gc.element).__name__, gc.element.id) for gc in en.ground_connections.values())
    assert earthed == [("Bus", "Terminal2"), ("VoltageSource", "External Grid")]


def test_dgs_unsupported_regulators(dgs_regulators_networks_dir):
    # Fixed taps (no automatic tap changing)
    with pytest.raises(RoseauLoadFlowException) as e:
        ElectricalNetwork.from_dgs_file(dgs_regulators_networks_dir / "multi" / "Closed_Delta_Lagging_Fixed_Tap.json")
    assert e.value.code == RoseauLoadFlowExceptionCode.DGS_NOT_SUPPORTED
    assert "no automatic tap changing" in e.value.msg

    data = json.loads((dgs_regulators_networks_dir / "multi" / "Closed_Delta_Lagging_103.json").read_text())
    config_index = data["TypVoltreg"]["Attributes"].index("config")

    # An open delta
    data_open_delta = copy.deepcopy(data)
    data_open_delta["TypVoltreg"]["Values"][0][config_index] = 4
    with pytest.raises(RoseauLoadFlowException) as e:
        ElectricalNetwork.from_dgs_dict(data_open_delta)
    assert e.value.code == RoseauLoadFlowExceptionCode.DGS_NOT_SUPPORTED
    assert "configuration 4" in e.value.msg

    # A star regulator on terminals without neutral
    data_star = copy.deepcopy(data)
    data_star["TypVoltreg"]["Values"][0][config_index] = 2
    with pytest.raises(RoseauLoadFlowException) as e:
        ElectricalNetwork.from_dgs_dict(data_star)
    assert e.value.code == RoseauLoadFlowExceptionCode.DGS_BAD_PHASE_TECHNOLOGY

    # An unknown closed delta connection
    data_bad_connection = copy.deepcopy(data)
    data_bad_connection["TypVoltreg"]["Values"][0][data["TypVoltreg"]["Attributes"].index("cldeltacn")] = 2
    with pytest.raises(RoseauLoadFlowException) as e:
        ElectricalNetwork.from_dgs_dict(data_bad_connection)
    assert e.value.code == RoseauLoadFlowExceptionCode.DGS_NOT_SUPPORTED
    assert "unknown closed delta connection 2" in e.value.msg


@pytest.mark.no_patch_engine
@pytest.mark.parametrize("name", ("LV_Line", "LV_network"))
def test_dgs_external_grid_earthing(dgs_networks_dir, name):
    """The earthed star point of the external grid earths the neutral of its terminal (as in
    PowerFactory): the voltages match PowerFactory's."""
    path = dgs_networks_dir / f"{name}.json"
    data = json.loads(path.read_text())
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        en = ElectricalNetwork.from_dgs_file(path, use_name_as_id=True)
    assert any(gc.element.id == next(iter(en.sources.values())).bus.id for gc in en.ground_connections.values())
    try:
        en.solve_load_flow()
    except RoseauLoadFlowException as e:
        if e.code == RoseauLoadFlowExceptionCode.LICENSE_ERROR:
            pytest.skip(e.msg)
        raise
    terms = data["ElmTerm"]
    for values in terms["Values"]:
        term = dict(zip(terms["Attributes"], values, strict=True))
        base = term["uknom"] * 1e3 / np.sqrt(3)
        expected = np.array([complex(term[f"m:ur:{p}"] or 0, term[f"m:ui:{p}"] or 0) for p in "ABC"])
        actual = en.buses[term["loc_name"]].res_potentials.m[:3] / base
        npt.assert_allclose(actual, expected, atol=1e-4, err_msg=term["loc_name"])
