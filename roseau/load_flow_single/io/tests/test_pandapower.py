import cmath
import math
import warnings

import numpy as np
import pandas as pd
import pytest
import shapely

import roseau.load_flow_single as rlfs

pp = pytest.importorskip("pandapower")

from roseau.load_flow_single.io.pandapower import pp_to_rlfs, rlfs_to_pp  # noqa: E402


@pytest.mark.no_patch_engine
def test_rlfs_to_pp_load_flow():
    """Export every supported rlfs element in a single network and compare the load flow results.

    ```
    |                              ExtGrid
    |                                 |
    |                         SrcBus (20 kV) [geo]
    |                     /                      \\
    |           Tr1 (tap=1.01)                Tr2 (tap=0.97)
    |                   |                          |
    |               LvBus1                      LvBus2
    |            /          \\                     |
    |    Line1 [geo]     Switch1 [closed]        Load3
    |         |                |
    |  End1Bus [geo]         SwBus
    |         |                |
    |       Load1            Line2
    |                          |
    |                       End2Bus
    |                          |
    |                        Load2
    ```
    """
    # Lambert 93 coordinates
    src_point = shapely.Point(652_000.0, 6_862_000.0)
    end1_point = shapely.Point(653_000.0, 6_863_000.0)
    line1_geom = shapely.LineString([src_point, end1_point])

    bus_src = rlfs.Bus(
        "SrcBus", nominal_voltage=20e3, min_voltage_level=0.95, max_voltage_level=1.05, geometry=src_point
    )
    bus_lv1 = rlfs.Bus("LvBus1", nominal_voltage=400, min_voltage_level=0.9, max_voltage_level=1.1)
    bus_lv2 = rlfs.Bus("LvBus2", nominal_voltage=400, min_voltage_level=0.9, max_voltage_level=1.1)
    bus_end1 = rlfs.Bus(
        "End1Bus", nominal_voltage=400, min_voltage_level=0.9, max_voltage_level=1.1, geometry=end1_point
    )
    bus_sw = rlfs.Bus("SwBus", nominal_voltage=400, min_voltage_level=0.9, max_voltage_level=1.1)
    bus_end2 = rlfs.Bus("End2Bus", nominal_voltage=400, min_voltage_level=0.9, max_voltage_level=1.1)

    rlfs.VoltageSource("ExtGrid", bus=bus_src, voltage=cmath.rect(21e3, math.pi / 6))

    # Shared parameters and taps that are not a multiple of the tap step
    tp = rlfs.TransformerParameters.from_catalogue("SE Minera AA0Ak 160kVA 20kV 410V Dyn11")
    rlfs.Transformer("Tr1", bus_hv=bus_src, bus_lv=bus_lv1, parameters=tp, tap=1.01)
    rlfs.Transformer("Tr2", bus_hv=bus_src, bus_lv=bus_lv2, parameters=tp, tap=0.97)

    lp = rlfs.LineParameters.from_catalogue("U_AL_3x240+95")
    rlfs.Line("Line1", bus1=bus_lv1, bus2=bus_end1, length=0.5, parameters=lp, geometry=line1_geom)
    rlfs.PowerLoad("Load1", bus=bus_end1, power=cmath.rect(80e3, math.acos(0.95)))

    rlfs.Switch("Switch1", bus1=bus_lv1, bus2=bus_sw, closed=True)
    rlfs.Line("Line2", bus1=bus_sw, bus2=bus_end2, length=0.3, parameters=lp)
    rlfs.PowerLoad("Load2", bus=bus_end2, power=cmath.rect(50e3, math.acos(0.9)))

    rlfs.PowerLoad("Load3", bus=bus_lv2, power=cmath.rect(130e3, math.acos(0.9)))

    en = rlfs.ElectricalNetwork.from_element(bus_src, crs="EPSG:2154")
    en.solve_load_flow()
    with warnings.catch_warnings(action="error"):
        pp_net = rlfs_to_pp(en)
    pp.runpp(pp_net, numba=False)

    # Every element is present under its rlfs id
    assert set(pp_net.bus["name"]) == {"SrcBus", "LvBus1", "LvBus2", "End1Bus", "SwBus", "End2Bus"}
    assert set(pp_net.line["name"]) == {"Line1", "Line2"}
    assert sorted(pp_net.trafo["name"]) == ["Tr1", "Tr2"]
    assert set(pp_net.switch["name"]) == {"Switch1"}
    assert set(pp_net.load["name"]) == {"Load1", "Load2", "Load3"}
    assert set(pp_net.ext_grid["name"]) == {"ExtGrid"}

    # Geometries are converted to WGS84
    src_lonlat = (2.345811958680679, 48.85624814096273)
    end1_lonlat = (2.3593296945912927, 48.865314749860595)
    pp_bus_geo = pp_net.bus.set_index("name")["geo"]
    pp_line_geo = pp_net.line.set_index("name")["geo"]
    assert shapely.equals_exact(shapely.from_geojson(pp_bus_geo["SrcBus"]), shapely.Point(src_lonlat), tolerance=1e-7)
    assert pd.isna(pp_bus_geo["LvBus1"])
    assert shapely.equals_exact(
        shapely.from_geojson(pp_line_geo["Line1"]), shapely.LineString([src_lonlat, end1_lonlat]), tolerance=1e-7
    )
    assert pd.isna(pp_line_geo["Line2"])

    assert pp_net.switch.set_index("name").at["Switch1", "closed"]

    # rlf's transformer is a Γ model (magnetizing admittance on the HV terminals, series impedance
    # on the LV side) while pandapower's "t" and "pi" models both route (part of) the magnetizing
    # current through the series impedance, so the transformer HV currents differ the most
    # (observed ~1.1e-4, ~2.7e-5 for the other quantities and ~1e-3 degrees on angles).
    pp_bus = pp_net.res_bus.set_index(pp_net.bus["name"])
    np.testing.assert_allclose(
        en.res_buses.loc[pp_bus.index, "voltage_level"].to_numpy(),
        pp_bus["vm_pu"].to_numpy(),
        rtol=1e-4,
        err_msg="Bus voltages",
    )
    np.testing.assert_allclose(
        np.angle(en.res_buses.loc[pp_bus.index, "voltage"], deg=True),
        pp_bus["va_degree"].to_numpy(),
        atol=5e-3,  # degrees
        err_msg="Bus voltage angles",
    )
    pp_line = pp_net.res_line.set_index(pp_net.line["name"])
    for line_name in ("Line1", "Line2"):
        np.testing.assert_allclose(
            np.abs(en.res_lines.loc[line_name, ["current1", "current2"]].to_numpy(dtype=complex)),
            pp_line.loc[line_name, ["i_from_ka", "i_to_ka"]].to_numpy(dtype=float) * 1e3,
            rtol=1e-4,
            err_msg=f"{line_name} currents",
        )
    pp_trafo = pp_net.res_trafo.set_index(pp_net.trafo["name"])
    for tr_name in ("Tr1", "Tr2"):
        np.testing.assert_allclose(
            abs(en.res_transformers.at[tr_name, "current_hv"]),
            pp_trafo.at[tr_name, "i_hv_ka"] * 1e3,
            rtol=3e-4,
            err_msg=f"{tr_name} HV current",
        )
        np.testing.assert_allclose(
            abs(en.res_transformers.at[tr_name, "current_lv"]),
            pp_trafo.at[tr_name, "i_lv_ka"] * 1e3,
            rtol=1e-4,
            err_msg=f"{tr_name} LV current",
        )

    # Round trip: the network converted back to rlfs gives the same results
    with warnings.catch_warnings(action="error"):
        en2 = pp_to_rlfs(pp_net, use_name_as_id=True)
    en2.solve_load_flow()
    assert {line.parameters.id for line in en2.lines.values()} == {"U_AL_3x240+95"}
    assert {tr.parameters.id for tr in en2.transformers.values()} == {"SE Minera AA0Ak 160kVA 20kV 410V Dyn11"}
    assert {tr_id: tr.tap for tr_id, tr in en2.transformers.items()} == pytest.approx({"Tr1": 1.01, "Tr2": 0.97})
    np.testing.assert_allclose(
        en2.res_buses.loc[en.res_buses.index, "voltage"].to_numpy(dtype=np.complex128),
        en.res_buses["voltage"].to_numpy(dtype=np.complex128),
        rtol=1e-12,
        err_msg="Round trip bus voltages",
    )


def test_rlfs_to_pp_transformers():
    bus_src = rlfs.Bus("SrcBus", nominal_voltage=20e3)
    rlfs.VoltageSource("ExtGrid", bus=bus_src, voltage=20e3)
    bus_lv1 = rlfs.Bus("LvBus1", nominal_voltage=400)
    bus_lv2 = rlfs.Bus("LvBus2", nominal_voltage=400)
    tp = rlfs.TransformerParameters.from_catalogue("SE Minera AA0Ak 160kVA 20kV 410V Dyn11")
    rlfs.Transformer("Tr1", bus_hv=bus_src, bus_lv=bus_lv1, parameters=tp, tap=1.0)
    rlfs.Transformer("Tr2", bus_hv=bus_src, bus_lv=bus_lv2, parameters=tp, tap=1.05)
    en = rlfs.ElectricalNetwork.from_element(bus_src)
    with warnings.catch_warnings(action="error"):
        pp_net = rlfs_to_pp(en)

    # Transformers sharing parameters are created once each
    trafo = pp_net.trafo.set_index("name")
    assert sorted(trafo.index) == ["Tr1", "Tr2"]
    assert (trafo["std_type"] == tp.id).all()
    assert (trafo["tap_side"] == "hv").all()
    assert trafo.at["Tr1", "tap_pos"] == 0.0
    assert trafo.at["Tr2", "tap_pos"] == pytest.approx((1 / 1.05 - 1) / 0.025)

    # Zero-sequence parameters are left unset
    assert (
        not {"vk0_percent", "vkr0_percent", "mag0_percent"}
        & pp_net.std_types["trafo"]["SE Minera AA0Ak 160kVA 20kV 410V Dyn11"].keys()
    )

    # Out of range tap positions are kept as is but warned about
    with pytest.warns(UserWarning, match=r"ids \['Tr2'\] have a tap position outside the range \[-1, 1\]"):
        pp_net = rlfs_to_pp(en, tap_min=-1, tap_max=1)
    assert pp_net.trafo.set_index("name").at["Tr2", "tap_pos"] == pytest.approx((1 / 1.05 - 1) / 0.025)


def test_rlfs_to_pp_buses():
    # Missing nominal voltage
    bus_src = rlfs.Bus("SrcBus")
    rlfs.VoltageSource("ExtGrid", bus=bus_src, voltage=20e3)
    bus2 = rlfs.Bus("Bus2", nominal_voltage=20e3, min_voltage_level=0.95, max_voltage_level=1.05)
    rlfs.Switch("Switch", bus1=bus_src, bus2=bus2)
    en = rlfs.ElectricalNetwork.from_element(bus_src)
    with pytest.raises(ValueError, match=r"Buses with ids \['SrcBus'\] have no nominal voltage defined"):
        rlfs_to_pp(en)

    # Missing voltage levels (pandapower drops the columns if all values are missing) and geometries
    # without CRS (considered to be in EPSG:4326)
    bus_src.nominal_voltage = 20e3
    bus_src.geometry = shapely.Point(2.35, 48.86)
    with warnings.catch_warnings(action="error"):
        pp_net = rlfs_to_pp(en)
    pp_bus = pp_net.bus.set_index("name")
    assert pd.isna(pp_bus.at["SrcBus", "max_vm_pu"])
    assert pd.isna(pp_bus.at["SrcBus", "min_vm_pu"])
    assert pp_bus.at["Bus2", "max_vm_pu"] == 1.05
    assert pp_bus.at["Bus2", "min_vm_pu"] == 0.95
    assert shapely.from_geojson(pp_bus.at["SrcBus", "geo"]) == shapely.Point(2.35, 48.86)
    assert pd.isna(pp_bus.at["Bus2", "geo"])


def test_rlfs_to_pp_lines():
    bus_src = rlfs.Bus("SrcBus", nominal_voltage=20e3)
    rlfs.VoltageSource("ExtGrid", bus=bus_src, voltage=20e3)
    bus2 = rlfs.Bus("Bus2", nominal_voltage=20e3)
    lp = rlfs.LineParameters("LP", z_line=0.1 + 0.1j, y_shunt=1e-6 + 3e-5j)
    rlfs.Line("Line", bus1=bus_src, bus2=bus2, length=1.0, parameters=lp)
    en = rlfs.ElectricalNetwork.from_element(bus_src)
    with pytest.warns(UserWarning, match=r"ids \['LP'\] have no ampacity, their pandapower `max_i_ka` defaults"):
        pp_net = rlfs_to_pp(en)

    line = pp_net.line.iloc[0]
    assert line["max_i_ka"] == 1.0
    assert line["g_us_per_km"] == pytest.approx(1.0)
    assert line["c_nf_per_km"] == pytest.approx(3e-5 / (2 * math.pi * 50) * 1e9)
    # Zero-sequence parameters are left unset
    assert (
        not {"r0_ohm_per_km", "x0_ohm_per_km", "g0_us_per_km", "c0_nf_per_km"} & pp_net.std_types["line"]["LP"].keys()
    )


def test_rlfs_to_pp_loads():
    bus_src = rlfs.Bus("SrcBus", nominal_voltage=20e3)
    rlfs.VoltageSource("ExtGrid", bus=bus_src, voltage=20e3)
    rlfs.PowerLoad("PowerLoad", bus=bus_src, power=10e3 + 2e3j)
    fp = rlfs.FlexibleParameter.p_max_u_consumption(u_min=18e3, u_down=19e3, s_max=20e3)
    rlfs.PowerLoad("FlexLoad", bus=bus_src, power=10e3, flexible_param=fp)
    rlfs.ImpedanceLoad("ImpLoad", bus=bus_src, impedance=100.0)
    rlfs.CurrentLoad("CurLoad", bus=bus_src, current=1.0)
    en = rlfs.ElectricalNetwork.from_element(bus_src)
    with pytest.warns(UserWarning, match=r"loads") as record:
        pp_net = rlfs_to_pp(en)
    messages = [str(w.message) for w in record]
    assert messages == [
        "Only constant-power loads are supported, ignored loads: ['CurLoad', 'ImpLoad']",
        (
            "Flexible loads with ids ['FlexLoad'] are exported as constant-power loads, their "
            "flexible parameters are ignored."
        ),
    ]

    load = pp_net.load.set_index("name")
    assert sorted(load.index) == ["FlexLoad", "PowerLoad"]
    assert load.at["PowerLoad", "p_mw"] == pytest.approx(0.01)
    assert load.at["PowerLoad", "q_mvar"] == pytest.approx(0.002)


def test_rlfs_to_pp_regulators():
    bus_src = rlfs.Bus("SrcBus", nominal_voltage=20e3)
    rlfs.VoltageSource("ExtGrid", bus=bus_src, voltage=20e3)
    bus2 = rlfs.Bus("Bus2", nominal_voltage=20e3)
    rp = rlfs.RegulatorParameters("RP", sn=1e6, un=20e3, z2=0.01, config="wye")
    rlfs.VoltageRegulator("Reg", bus1=bus_src, bus2=bus2, parameters=rp)
    en = rlfs.ElectricalNetwork.from_element(bus_src)
    with pytest.warns(UserWarning, match=r"Voltage regulators are not supported yet .* Ignored regulators: \['Reg'\]"):
        pp_net = rlfs_to_pp(en)
    assert set(pp_net.bus["name"]) == {"SrcBus", "Bus2"}


def test_pp_to_rlfs_buses():
    pp_net = pp.create_empty_network(name="Test")
    bus0 = pp.create_bus(pp_net, vn_kv=20, name="Src", geodata=(2.35, 48.86), min_vm_pu=0.95, max_vm_pu=1.05)
    bus1 = pp.create_bus(pp_net, vn_kv=20, name="Bus1")
    pp.create_bus(pp_net, vn_kv=20, name="Island")
    pp.create_switch(pp_net, bus=bus0, element=bus1, et="b", name="Sw1")
    pp.create_ext_grid(pp_net, bus=bus0, vm_pu=1.02, va_degree=30, name="ExtGrid")
    with pytest.warns(
        UserWarning,
        match=r"^1 buses are not connected to the ext_grid 0, they are not included in the network as rlfs "
        r"does not support separate subnetworks: 2$",
    ):
        en = pp_to_rlfs(pp_net)
    assert en.name == "Test"
    assert en.crs == "EPSG:4326"
    assert set(en.buses) == {0, 1}
    assert en.buses[0].geometry == shapely.Point(2.35, 48.86)
    assert en.buses[0].nominal_voltage.m == 20e3
    assert en.buses[0].min_voltage_level.m == 0.95
    assert en.buses[0].max_voltage_level.m == 1.05
    assert en.buses[1].geometry is None
    # pandapower's defaults for buses without limits when other buses have some
    assert en.buses[1].min_voltage_level.m == 0.0
    assert en.buses[1].max_voltage_level.m == 2.0
    assert en.sources[0].voltage.m == pytest.approx(cmath.rect(20.4e3, math.pi / 6))

    # Names as ids
    with pytest.warns(UserWarning, match=r"1 buses are not connected to the ext_grid 'ExtGrid'"):
        en = pp_to_rlfs(pp_net, use_name_as_id=True)
    assert set(en.buses) == {"Src", "Bus1"}
    assert set(en.switches) == {"Sw1"}
    pp_net.bus.at[bus1, "name"] = "Src"
    with pytest.raises(ValueError, match=r"pandapower 'bus' table names are not unique: \['Src'\]"):
        pp_to_rlfs(pp_net, use_name_as_id=True)

    # No ext_grid
    pp_net.ext_grid = pp_net.ext_grid.iloc[0:0]
    with pytest.raises(ValueError, match=r"The pandapower network has no ext_grid"):
        pp_to_rlfs(pp_net)


def test_pp_to_rlfs_lines():
    pp_net = pp.create_empty_network()
    bus0, bus1, bus2, bus3, bus4 = (pp.create_bus(pp_net, vn_kv=0.4) for _ in range(5))
    pp.create_ext_grid(pp_net, bus=bus0)
    pp.create_line(pp_net, bus0, bus1, length_km=0.1, std_type="NAYY 4x150 SE", geodata=[(0, 0), (1, 1)])
    pp.create_line(pp_net, bus1, bus2, length_km=0.2, std_type="NAYY 4x150 SE", max_loading_percent=80)
    line2 = pp.create_line(pp_net, bus3, bus4, length_km=0.4, std_type="NAYY 4x150 SE")
    pp_net.line.at[line2, "r_ohm_per_km"] = 0.3  # Differs from its std type
    pp.create_line_from_parameters(
        pp_net, bus0, bus4, length_km=0.5, r_ohm_per_km=0.1, x_ohm_per_km=0.1, c_nf_per_km=0, max_i_ka=0.1
    )
    line4 = pp.create_line(pp_net, bus0, bus2, length_km=0.7, std_type="NAYY 4x150 SE")
    pp.create_switch(pp_net, bus=bus0, element=line4, et="l", closed=False)
    with pytest.warns(UserWarning, match=r"^Lines with ids \[4\] have an open switch at one of their ends, they"):
        en = pp_to_rlfs(pp_net)

    assert set(en.lines) == {0, 1, 2, 3}
    lp = en.lines[0].parameters
    assert lp.id == "NAYY 4x150 SE"
    assert lp.z_line.m == pytest.approx(0.208 + 0.08j)
    assert lp.y_shunt.m == pytest.approx(261e-9 * 2 * math.pi * 50 * 1j)
    assert lp.ampacity.m == pytest.approx(270)
    assert lp.line_type == rlfs.LineType.UNDERGROUND
    assert lp.section.m == 150
    assert en.lines[0].geometry == shapely.LineString([(0, 0), (1, 1)])
    assert en.lines[0].max_loading.m == 1.0
    # Same values, same parameters
    assert en.lines[1].parameters is lp
    assert en.lines[1].max_loading.m == pytest.approx(0.8)
    # Values differing from the std type
    assert en.lines[2].parameters.id == "NAYY 4x150 SE-1"
    assert en.lines[2].parameters.z_line.m == pytest.approx(0.3 + 0.08j)
    # No std type
    assert en.lines[3].parameters.id == "3"
    assert en.lines[3].parameters.z_line.m == pytest.approx(0.1 + 0.1j)


def test_pp_to_rlfs_transformers():
    pp_net = pp.create_empty_network()
    bus_hv = pp.create_bus(pp_net, vn_kv=20)
    buses_lv = [pp.create_bus(pp_net, vn_kv=0.4) for _ in range(6)]
    pp.create_ext_grid(pp_net, bus=bus_hv)
    pp.create_transformer(pp_net, bus_hv, buses_lv[0], std_type="0.4 MVA 20/0.4 kV", tap_pos=2)
    pp.create_transformer(pp_net, bus_hv, buses_lv[1], std_type="0.4 MVA 20/0.4 kV", tap_pos=1, max_loading_percent=90)
    tr2 = pp.create_transformer(pp_net, bus_hv, buses_lv[2], std_type="0.4 MVA 20/0.4 kV", tap_pos=-1)
    pp_net.trafo.loc[tr2, ["tap_side", "tap_neutral"]] = ["lv", 1]
    tr3 = pp.create_transformer(pp_net, bus_hv, buses_lv[3], std_type="0.25 MVA 20/0.4 kV")
    pp_net.trafo.at[tr3, "shift_degree"] = 330
    pp.create_transformer_from_parameters(
        pp_net,
        bus_hv,
        buses_lv[4],
        sn_mva=0.1,
        vn_hv_kv=20,
        vn_lv_kv=0.4,
        vkr_percent=1.5,
        vk_percent=4,
        pfe_kw=0.3,
        i0_percent=0.5,
        shift_degree=0,
    )
    tr5 = pp.create_transformer(pp_net, bus_hv, buses_lv[5], std_type="0.4 MVA 20/0.4 kV", tap_pos=1)
    pp_net.trafo.at[tr5, "tap_changer_type"] = "Ideal"
    with pytest.warns(UserWarning, match=r"^Transformers with ids \[5\] have an unsupported tap changer"):
        en = pp_to_rlfs(pp_net)

    # HV-side tap
    tr = en.transformers[0]
    tp = tr.parameters
    assert tp.id == "0.4 MVA 20/0.4 kV"
    assert tp.vg == "Dyn5"
    assert tp.sn.m == pytest.approx(400e3)
    assert tp.vsc.m == pytest.approx(0.06)
    assert tp.psc.m == pytest.approx(0.01425 * 400e3)
    assert tp.p0.m == pytest.approx(1350)
    assert tp.i0.m == pytest.approx(0.003375)
    assert tr.tap == pytest.approx(1 / 1.05)
    assert tr.max_loading.m == 1.0
    # Same values, same parameters
    tr = en.transformers[1]
    assert tr.parameters is tp
    assert tr.tap == pytest.approx(1 / 1.025)
    assert tr.max_loading.m == pytest.approx(0.9)
    # LV-side tap with a non-zero neutral position: the impedance is scaled by the tap squared
    tr = en.transformers[2]
    assert tr.parameters.id == "0.4 MVA 20/0.4 kV-1"
    assert tr.parameters.vsc.m == pytest.approx(0.06 * 0.95**2)
    assert tr.parameters.psc.m == pytest.approx(0.01425 * 400e3 * 0.95**2)
    assert tr.tap == pytest.approx(0.95)
    # The phase shift, not the vector group, defines the clock number
    assert en.transformers[3].parameters.vg == "Yzn11"
    # No vector group: the windings have no impact on the balanced model
    assert en.transformers[4].parameters.id == "4"
    assert en.transformers[4].parameters.vg == "Yyn0"
    # Unsupported tap changer
    assert en.transformers[5].parameters is en.transformers[0].parameters
    assert en.transformers[5].tap == 1.0


def test_pp_to_rlfs_loads_and_switches():
    pp_net = pp.create_empty_network()
    bus0, bus1, bus2, bus3 = (pp.create_bus(pp_net, vn_kv=0.4) for _ in range(4))
    pp.create_ext_grid(pp_net, bus=bus0)
    pp.create_line(pp_net, bus0, bus2, length_km=0.1, std_type="NAYY 4x150 SE")
    pp.create_switch(pp_net, bus=bus0, element=bus1, et="b", closed=True)
    pp.create_switch(pp_net, bus=bus1, element=bus2, et="b", closed=False, z_ohm=0.1)
    # Only reachable through an open switch
    pp.create_switch(pp_net, bus=bus2, element=bus3, et="b", closed=False)
    pp.create_load(pp_net, bus1, p_mw=0.01, q_mvar=0.002)
    pp.create_load(pp_net, bus1, p_mw=0.01, q_mvar=0.0, const_z_p_percent=50)
    pp.create_sgen(pp_net, bus1, p_mw=0.005)
    with pytest.warns(UserWarning, match=r"support|converted") as record:
        en = pp_to_rlfs(pp_net)
    assert [str(w.message) for w in record] == [
        "pandapower elements of types ['sgen'] are not supported and are ignored.",
        "ZIP loads with ids [1] are converted to constant-power loads.",
        (
            "Switches with ids [1] have a non-zero impedance, which is not supported. They are converted "
            "to ideal switches."
        ),
        (
            "1 buses are not connected to the ext_grid 0, they are not included in the network as rlfs does "
            "not support separate subnetworks: 3"
        ),
    ]
    assert set(en.buses) == {0, 1, 2}
    assert set(en.switches) == {0, 1}
    assert en.switches[0].closed
    assert not en.switches[1].closed
    assert set(en.loads) == {0, 1}
    assert en.loads[0].power.m == pytest.approx(10e3 + 2e3j)
    assert en.loads[1].power.m == pytest.approx(10e3)
