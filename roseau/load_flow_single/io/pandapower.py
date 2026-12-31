"""Conversion of rlfs networks to and from pandapower (experimental).

Requires pandapower 3.5.0 or higher: older versions of ``pandapower.create_transformers`` do not
copy the phase shift and tap changer parameters from the transformer standard type.
"""

import cmath
import math
import textwrap
import time
from collections.abc import Collection, Generator
from contextlib import contextmanager
from typing import Any

import numpy as np
import pandapower as pp
import pandas as pd
import pyproj
import shapely as shp

import roseau.load_flow_single as rlfs
from roseau.load_flow.typing import CRSLike, Id
from roseau.load_flow.utils import warn_external

# GeoJSON coordinates (pandapower's "geo" columns) are always WGS84 longitude/latitude
GEOJSON_CRS = "EPSG:4326"


@contextmanager
def profiler(description: str, /, *, verbose: bool = True) -> Generator[None]:
    t1 = time.perf_counter()
    yield
    t2 = time.perf_counter()
    if verbose:
        print(f"{description} in {(t2 - t1) * 1000:.3f} ms.")


def _geometries_to_geojson(geoms: Collection[shp.Geometry | None], crs: CRSLike | None) -> np.ndarray:
    """Convert geometries to GeoJSON strings in WGS84, keeping ``None`` for missing geometries."""
    arr = np.asarray(geoms, dtype=object)
    if crs is not None:
        transformer = pyproj.Transformer.from_crs(crs, GEOJSON_CRS, always_xy=True)
        arr = shp.transform(arr, lambda xy: np.column_stack(transformer.transform(xy[:, 0], xy[:, 1])))
    return shp.to_geojson(arr)


def rlfs_to_pp(
    en: rlfs.ElectricalNetwork,
    *,
    # create_empty_network parameters
    f_hz: float = 50.0,
    sn_mva: float = 1.0,
    add_stdtypes: bool = True,
    # transformer parameters
    tap_step_percent: float = 2.5,
    tap_min: int = -2,
    tap_max: int = 2,
    # debugging
    profile: bool = False,
) -> pp.pandapowerNet:
    """Convert an rlfs electrical network to a pandapower network.

    Parameters
    ----------
    en
        The rlfs electrical network to convert.
    f_hz : default 50.0
        The system frequency in Hz.
    sn_mva : default 1.0
        The system base power in MVA.
    add_stdtypes : default True
        Whether to add standard types for lines and transformers.
    tap_step_percent : default 2.5
        The tap step size in percent of the transformers' tap changer, modeled on the HV side. An
        rlfs ``tap`` is converted to the (possibly fractional) position ``(1 / tap - 1) / step``, so
        ``tap=1.025`` maps to position ``-0.976``.
    tap_min : default -2
        The minimum tap position for transformers.
    tap_max : default 2
        The maximum tap position for transformers. A warning is issued for transformers whose
        position falls outside ``[tap_min, tap_max]``.
    profile : default False
        If ``True``, print the time taken to convert each type of element.

    Geometries are converted to WGS84 (EPSG:4326) as required by GeoJSON. If the network has no CRS,
    they are considered to be in EPSG:4326 already.
    """
    no_nominal_voltage = [bus.id for bus in en.buses.values() if bus._nominal_voltage is None]
    if no_nominal_voltage:
        raise ValueError(f"Buses with ids {no_nominal_voltage} have no nominal voltage defined.")
    # TODO: export voltage regulators
    if en.regulators:
        warn_external(
            f"Voltage regulators are not supported yet and are not exported, the buses they connect "
            f"are disconnected in the pandapower network. Ignored regulators: {list(en.regulators)}"
        )

    pp_net = pp.create_empty_network(name=en.name, f_hz=f_hz, sn_mva=sn_mva, add_stdtypes=add_stdtypes)

    # Create std types
    with profiler("Created line types", verbose=profile):
        rlfs_line_parameters_to_pp(pp_net, lines=en.lines.values())
    with profiler("Created transformer types", verbose=profile):
        rlfs_transformer_parameters_to_pp(
            pp_net,
            transformers=en.transformers.values(),
            tap_step_percent=tap_step_percent,
            tap_min=tap_min,
            tap_max=tap_max,
        )

    # Create buses
    with profiler("Created buses", verbose=profile):
        pp_bus_index_by_rlf_id = rlfs_buses_to_pp(pp_net, buses=en.buses.values(), crs=en.crs)

    # Create branches
    with profiler("Created lines", verbose=profile):
        rlfs_lines_to_pp(pp_net, lines=en.lines.values(), pp_bus_index_by_rlf_id=pp_bus_index_by_rlf_id, crs=en.crs)
    with profiler("Created transformers", verbose=profile):
        rlfs_transformers_to_pp(
            pp_net,
            transformers=en.transformers.values(),
            pp_bus_index_by_rlf_id=pp_bus_index_by_rlf_id,
            tap_step_percent=tap_step_percent,
            tap_min=tap_min,
            tap_max=tap_max,
        )
    with profiler("Created switches", verbose=profile):
        rlfs_switches_to_pp(pp_net, switches=en.switches.values(), pp_bus_index_by_rlf_id=pp_bus_index_by_rlf_id)

    # Create loads and sources
    with profiler("Created loads", verbose=profile):
        rlfs_loads_to_pp(pp_net, loads=en.loads.values(), pp_bus_index_by_rlf_id=pp_bus_index_by_rlf_id)
    with profiler("Created sources", verbose=profile):
        rlfs_sources_to_pp(pp_net, sources=en.sources.values(), pp_bus_index_by_rlf_id=pp_bus_index_by_rlf_id)

    return pp_net


def rlfs_line_parameters_to_pp(pp_net: pp.pandapowerNet, lines: Collection[rlfs.Line]) -> int:
    line_types_data = {}
    no_ampacity: list[Id] = []

    for line in lines:
        lp = line.parameters
        name = str(lp.id)
        if name in line_types_data:
            continue  # Skip if already created

        z1, y1 = lp._z_line, lp._y_shunt
        omega = 2 * math.pi * pp_net.f_hz
        if lp._ampacity is None:
            no_ampacity.append(lp.id)
        line_types_data[name] = {
            "r_ohm_per_km": z1.real,  # Resistance in ohm/km,
            "x_ohm_per_km": z1.imag,  # Reactance in ohm/km
            "g_us_per_km": y1.real * 1e6,  # Shunt conductance in µS/km
            "c_nf_per_km": y1.imag / omega * 1e9,  # Capacitance in nF/km
            # TODO: add zero-sequence parameters (r0_ohm_per_km, x0_ohm_per_km, g0_us_per_km,
            # c0_nf_per_km). RLFS has none, left unset rather than guessed.
            "max_i_ka": (lp._ampacity or 1e3) / 1e3,  # Max current in kA (required by pandapower)
            "q_mm2": lp._section,  # Conductor cross-section in mm²
            "type": "cs" if lp._line_type == rlfs.LineType.UNDERGROUND else "ol",
        }
    if no_ampacity:
        warn_external(
            f"Line parameters with ids {no_ampacity} have no ampacity, their pandapower `max_i_ka` defaults to 1 kA."
        )
    pp.create_std_types(pp_net, data=line_types_data, element="line", overwrite=True)
    return len(line_types_data)


def rlfs_transformer_parameters_to_pp(
    pp_net: pp.pandapowerNet,
    transformers: Collection[rlfs.Transformer],
    tap_step_percent: float,
    tap_min: int = -2,
    tap_max: int = 2,
) -> int:
    trafo_types_data = {}
    for tr in transformers:
        tp = tr.parameters
        name = str(tp.id)
        if name in trafo_types_data:
            continue  # Skip if already created

        vk_percent = tp.vsc.m * 100  # Low side impedance in %
        vkr_percent = tp.psc.m / tp._sn * 100  # Low side resistance in %

        trafo_types_data[name] = {
            "sn_mva": tp._sn / 1e6,  # Nominal power in MVA
            "vn_hv_kv": tp._uhv / 1e3,  # Rated voltage on high-voltage side in kV,
            "vn_lv_kv": tp._ulv / 1e3,  # Rated voltage on low-voltage side in kV,
            "vk_percent": vk_percent,  # Low side impedance in %
            "vkr_percent": vkr_percent,  # Low side resistance in %
            # TODO: add zero-sequence parameters (vk0_percent, vkr0_percent, mag0_percent, mag0_rx,
            # si0_hv_partial). RLFS has none, left unset rather than guessed.
            "pfe_kw": tp.p0.m / 1e3,  # Iron losses in kW
            "i0_percent": tp.i0.m * 100,  # Open-circuit current in %
            "vector_group": tp.vg,
            "shift_degree": tp.clock * 30,  # Phase shift in degrees
            "tap_changer_type": "Ratio",
            "tap_max": tap_max,
            "tap_min": tap_min,
            "tap_neutral": 0,
            # rlfs taps keep the LV impedance fixed, a pandapower LV-side tap would scale it by tap²
            "tap_side": "hv",
            "tap_step_degree": 0,
            "tap_step_percent": tap_step_percent,
        }

    pp.create_std_types(pp_net, data=trafo_types_data, element="trafo", overwrite=True)
    return len(trafo_types_data)


def rlfs_buses_to_pp(
    pp_net: pp.pandapowerNet, buses: Collection[rlfs.Bus], crs: CRSLike | None = None
) -> dict[Id, int]:
    rlf_ids: list[int | str] = []
    names: list[str] = []
    vn_kv: list[float] = []
    max_vm_pu: list[float] = []
    min_vm_pu: list[float] = []
    geoms = []
    # geodata: list[tuple[float, float]] = []
    for bus in buses:
        rlf_ids.append(bus.id)
        names.append(str(bus.id))
        assert bus._nominal_voltage is not None, f"Bus {bus.id} has no nominal voltage defined."
        vn_kv.append(bus._nominal_voltage / 1e3)
        max_vm_pu.append(math.nan if bus._max_voltage_level is None else bus._max_voltage_level)
        min_vm_pu.append(math.nan if bus._min_voltage_level is None else bus._min_voltage_level)
        # geodata.append(None if bus.geometry is None else bus.geometry.centroid.coords[0])
        geoms.append(bus.geometry)
    indices = pp.create_buses(
        pp_net,
        len(buses),
        name=names,
        vn_kv=vn_kv,
        max_vm_pu=max_vm_pu,
        min_vm_pu=min_vm_pu,
        # Passing a geodata list with `(NaN, NaN)` or `None` raises in `pp.create_buses`.
        # Bypass to gracefully handle buses with no geometry
        # geodata=geodata,
    )
    assert "geo" in pp_net.bus.columns, "The 'geo' column is missing in the pandapower 'bus' table"
    pp_net.bus["geo"] = _geometries_to_geojson(geoms, crs=crs)
    return dict(zip(rlf_ids, indices.tolist(), strict=True))


def rlfs_lines_to_pp(
    pp_net: pp.pandapowerNet,
    lines: Collection[rlfs.Line],
    pp_bus_index_by_rlf_id: dict[Id, int],
    crs: CRSLike | None = None,
) -> None:
    if not lines:
        return
    names: list[str] = []
    from_buses: list[int] = []
    to_buses: list[int] = []
    length_km: list[float] = []
    std_type: list[str] = []
    max_loading_percent: list[float] = []
    geoms = []
    for line in lines:
        names.append(str(line.id))
        from_buses.append(pp_bus_index_by_rlf_id[line.bus1.id])
        to_buses.append(pp_bus_index_by_rlf_id[line.bus2.id])
        length_km.append(line._length)
        std_type.append(str(line.parameters.id))
        max_loading_percent.append(line._max_loading * 100)
        geoms.append(line.geometry)
    pp.create_lines(
        pp_net,
        from_buses=from_buses,
        to_buses=to_buses,
        length_km=length_km,
        std_type=std_type,
        name=names,
        max_loading_percent=max_loading_percent,
        # Passing a per-line geodata list can't represent "no geometry" (an empty coordinate list
        # still produces an empty, non-null LineString). Assign the "geo" column directly instead,
        # like rlfs_buses_to_pp does, so lines without geometry get a true null.
    )
    assert "geo" in pp_net.line.columns, "The 'geo' column is missing in the pandapower 'line' table"
    pp_net.line["geo"] = _geometries_to_geojson(geoms, crs=crs)


def rlfs_transformers_to_pp(
    pp_net: pp.pandapowerNet,
    transformers: Collection[rlfs.Transformer],
    pp_bus_index_by_rlf_id: dict[Id, int],
    tap_step_percent: float,
    tap_min: int = -2,
    tap_max: int = 2,
) -> None:
    if not transformers:
        return
    names: dict[Id, list[str]] = {}
    hv_buses: dict[Id, list[int]] = {}
    lv_buses: dict[Id, list[int]] = {}
    tap_positions: dict[Id, list[float]] = {}
    max_loading_percents: dict[Id, list[float]] = {}
    out_of_range_taps: list[Id] = []
    tap_step = tap_step_percent / 100
    for tr in transformers:
        tp_id = tr.parameters.id
        names.setdefault(tp_id, []).append(str(tr.id))
        hv_buses.setdefault(tp_id, []).append(pp_bus_index_by_rlf_id[tr.bus_hv.id])
        lv_buses.setdefault(tp_id, []).append(pp_bus_index_by_rlf_id[tr.bus_lv.id])
        # HV-side tap: the HV rated voltage is scaled by 1/tap; positions are not rounded to steps
        tap_pos = (1 / tr._tap - 1) / tap_step
        if not tap_min <= tap_pos <= tap_max:
            out_of_range_taps.append(tr.id)
        tap_positions.setdefault(tp_id, []).append(tap_pos)
        max_loading_percents.setdefault(tp_id, []).append(tr._max_loading * 100)
    if out_of_range_taps:
        warn_external(
            f"Transformers with ids {out_of_range_taps} have a tap position outside the range "
            f"[{tap_min}, {tap_max}] for a tap step of {tap_step_percent}%."
        )
    for tp_id in names:
        pp.create_transformers(
            pp_net,
            hv_buses=hv_buses[tp_id],
            lv_buses=lv_buses[tp_id],
            std_type=str(tp_id),
            name=names[tp_id],
            tap_pos=np.array(tap_positions[tp_id]),  # fractional positions, the column is float
            max_loading_percent=max_loading_percents[tp_id],
        )


def rlfs_switches_to_pp(
    pp_net: pp.pandapowerNet,
    switches: Collection[rlfs.Switch],
    pp_bus_index_by_rlf_id: dict[Id, int],
) -> None:
    if not switches:
        return
    names: list[str] = []
    buses: list[int] = []
    elements: list[int] = []
    closed: list[bool] = []
    for switch in switches:
        buses.append(pp_bus_index_by_rlf_id[switch.bus1.id])
        elements.append(pp_bus_index_by_rlf_id[switch.bus2.id])
        names.append(str(switch.id))
        closed.append(switch.closed)
    pp.create_switches(pp_net, buses=buses, elements=elements, et="b", type="LS", closed=closed, name=names)


def rlfs_loads_to_pp(
    pp_net: pp.pandapowerNet,
    loads: Collection[rlfs.AbstractLoad],
    pp_bus_index_by_rlf_id: dict[Id, int],
) -> None:
    if not loads:
        return
    names: list[str] = []
    buses: list[int] = []
    p_mw: list[float] = []
    q_mvar: list[float] = []
    skipped: list[Id] = []
    flexible: list[Id] = []
    for load in loads:
        if not isinstance(load, rlfs.PowerLoad):
            # TODO: handle other load types
            skipped.append(load.id)
            continue
        if load.is_flexible:
            flexible.append(load.id)
        s_mva = load._power / 1e6
        buses.append(pp_bus_index_by_rlf_id[load.bus.id])
        p_mw.append(s_mva.real)
        q_mvar.append(s_mva.imag)
        names.append(str(load.id))
    if skipped:
        warn_external(f"Only constant-power loads are supported, ignored loads: {skipped}")
    if flexible:
        warn_external(
            f"Flexible loads with ids {flexible} are exported as constant-power loads, their "
            f"flexible parameters are ignored."
        )
    # RLFS loads are always wye-connected
    pp.create_loads(pp_net, buses=buses, p_mw=p_mw, q_mvar=q_mvar, name=names, type="wye")


def rlfs_sources_to_pp(
    pp_net: pp.pandapowerNet,
    sources: Collection[rlfs.VoltageSource],
    pp_bus_index_by_rlf_id: dict[Id, int],
) -> None:
    for source in sources:
        vn = source.bus._nominal_voltage
        assert vn is not None, f"Bus {source.bus.id} has no nominal voltage defined."
        vm, va = cmath.polar(source._voltage)
        pp.create_ext_grid(
            pp_net,
            bus=pp_bus_index_by_rlf_id[source.bus.id],
            vm_pu=vm / vn,
            va_degree=math.degrees(va),
            name=str(source.id),
        )


#
# pandapower -> rlfs
#
# TODO: support the following pandapower columns, currently ignored:
# - `in_service` of all elements (out of service elements are converted as in service)
# - `scaling` of loads
# - `parallel` of lines and transformers
# - `df` (derating factor) of lines and transformers, in their maximum loading
#
# Optional pandapower columns, which only exist when set on some element (e.g. `min_vm_pu`,
# `max_loading_percent`, `vector_group`), are read with `getattr`.
_PP_HANDLED_TABLES = frozenset({"bus", "line", "trafo", "switch", "load", "ext_grid", "measurement"})
_PP_LINE_TYPES = {"cs": rlfs.LineType.UNDERGROUND, "ol": rlfs.LineType.OVERHEAD}
_PP_ZIP_COLUMNS = ("const_z_p_percent", "const_i_p_percent", "const_z_q_percent", "const_i_q_percent")


def pp_to_rlfs(
    pp_net: pp.pandapowerNet, *, use_name_as_id: bool = False, profile: bool = False
) -> rlfs.ElectricalNetwork:
    """Convert a pandapower network to an rlfs electrical network.

    The following pandapower elements are supported: bus, line, trafo, switch, load and ext_grid. A
    warning is issued for elements of other types, which are ignored. The ``in_service``,
    ``parallel`` and ``df`` columns and the ``scaling`` of loads are not supported yet.

    rlfs does not support separate subnetworks: only the part of the network connected to the
    ext_grid with the highest voltage magnitude is returned. A warning is issued for the buses left
    out.

    Line and transformer parameters are created for each distinct set of values found in the
    pandapower tables, named after their pandapower std type when they have one.

    Transformers with an LV-side tap get dedicated parameters, as pandapower scales their series
    impedance with the tap. pandapower also scales the magnetizing branch of transformers with an
    HV-side tap, this is not reproduced (the effect on the results is negligible).

    Parameters
    ----------
    pp_net
        The pandapower network to convert.
    use_name_as_id : default False
        If ``False``, use the pandapower index as the ID of the corresponding rlfs element. If
        ``True``, use the ``name`` column of pandapower elements, the names must then be unique for
        each element type.
    profile : default False
        If ``True``, print the time taken to convert each type of element.

    Returns
    -------
        The corresponding rlfs electrical network.
    """
    unsupported = [
        table
        for table in pp.toolbox.pp_elements()
        if table not in _PP_HANDLED_TABLES and table in pp_net and not pp_net[table].empty
    ]
    if unsupported:
        warn_external(f"pandapower elements of types {unsupported} are not supported and are ignored.")

    with profiler("Created buses", verbose=profile):
        rlfs_buses_by_pp_index = pp_buses_to_rlfs(pp_net, use_name_as_id=use_name_as_id)

    with profiler("Created lines", verbose=profile):
        pp_lines_to_rlfs(pp_net, rlfs_buses_by_pp_index=rlfs_buses_by_pp_index, use_name_as_id=use_name_as_id)
    with profiler("Created transformers", verbose=profile):
        pp_trafos_to_rlfs(pp_net, rlfs_buses_by_pp_index=rlfs_buses_by_pp_index, use_name_as_id=use_name_as_id)
    with profiler("Created closed switches", verbose=profile):
        pp_switches_to_rlfs(
            pp_net, rlfs_buses_by_pp_index=rlfs_buses_by_pp_index, use_name_as_id=use_name_as_id, closed=True
        )

    with profiler("Created loads", verbose=profile):
        pp_loads_to_rlfs(pp_net, rlfs_buses_by_pp_index=rlfs_buses_by_pp_index, use_name_as_id=use_name_as_id)
    with profiler("Created sources", verbose=profile):
        sources = pp_ext_grids_to_rlfs(
            pp_net, rlfs_buses_by_pp_index=rlfs_buses_by_pp_index, use_name_as_id=use_name_as_id
        )

    if not sources:
        raise ValueError("The pandapower network has no ext_grid.")
    slack = max(sources, key=lambda s: abs(s._voltage))
    en = rlfs.ElectricalNetwork.from_element(slack.bus, name=pp_net.name or "Network", crs=GEOJSON_CRS)
    # Open switches are added afterwards, only between buses of the network: rlfs does not accept
    # buses that are only reachable through an open switch
    with profiler("Created open switches", verbose=profile):
        pp_switches_to_rlfs(
            pp_net,
            rlfs_buses_by_pp_index={i: bus for i, bus in rlfs_buses_by_pp_index.items() if bus.id in en.buses},
            use_name_as_id=use_name_as_id,
            closed=False,
        )
    left_out = [bus.id for bus in rlfs_buses_by_pp_index.values() if bus.id not in en.buses]
    if left_out:
        warn_external(
            f"{len(left_out)} buses are not connected to the ext_grid {slack.id!r}, they are not included "
            f"in the network as rlfs does not support separate subnetworks: "
            f"{textwrap.shorten(', '.join(map(repr, left_out)), width=200)}"
        )
    return en


def _check_unique_names(df: pd.DataFrame, table: str) -> None:
    names = df["name"]
    if names.hasnans:
        raise ValueError(f"pandapower {table!r} table has missing names.")
    if not names.is_unique:
        duplicated = sorted(names[names.duplicated()].unique())
        raise ValueError(f"pandapower {table!r} table names are not unique: {duplicated}.")


def _element_id(row: Any, *, use_name_as_id: bool) -> Id:
    return row.name if use_name_as_id else int(row.Index)


def _unique_id(candidate: str, used_ids: set[str]) -> str:
    """Return `candidate`, or a suffixed variant of it, that is not already in `used_ids`."""
    unique_id = candidate
    suffix = 1
    while unique_id in used_ids:
        unique_id = f"{candidate}-{suffix}"
        suffix += 1
    used_ids.add(unique_id)
    return unique_id


def _or(value: Any, default: Any) -> Any:
    """Return `value`, or `default` if it is missing (``None`` or ``NaN``)."""
    return default if pd.isna(value) else value


def _open_switch_elements(pp_net: pp.pandapowerNet, et: str) -> set[int]:
    switch = pp_net.switch
    return set(switch.loc[(switch["et"] == et) & ~switch["closed"].astype(bool), "element"])


def pp_buses_to_rlfs(pp_net: pp.pandapowerNet, *, use_name_as_id: bool) -> dict[int, rlfs.Bus]:
    bus = pp_net.bus
    if use_name_as_id:
        _check_unique_names(bus, "bus")
    has_geo = "geo" in bus.columns
    rlfs_buses_by_pp_index: dict[int, rlfs.Bus] = {}
    for row in bus.itertuples():
        geometry = shp.from_geojson(row.geo) if has_geo and not pd.isna(row.geo) else None
        rlfs_buses_by_pp_index[row.Index] = rlfs.Bus(
            id=_element_id(row, use_name_as_id=use_name_as_id),
            geometry=geometry,
            nominal_voltage=row.vn_kv * 1e3,  # V
            min_voltage_level=_or(getattr(row, "min_vm_pu", math.nan), None),
            max_voltage_level=_or(getattr(row, "max_vm_pu", math.nan), None),
        )
    return rlfs_buses_by_pp_index


def pp_lines_to_rlfs(
    pp_net: pp.pandapowerNet, *, rlfs_buses_by_pp_index: dict[int, rlfs.Bus], use_name_as_id: bool
) -> list[rlfs.Line]:
    line = pp_net.line
    if use_name_as_id:
        _check_unique_names(line, "line")
    open_lines = _open_switch_elements(pp_net, "l")
    omega = 2 * math.pi * pp_net.f_hz
    params_by_values: dict[tuple, rlfs.LineParameters] = {}
    used_params_ids: set[str] = set()
    lines: list[rlfs.Line] = []
    skipped_open: list[Id] = []
    for row in line.itertuples():
        line_id = _element_id(row, use_name_as_id=use_name_as_id)
        if row.Index in open_lines:
            skipped_open.append(line_id)
            continue
        z_line = complex(row.r_ohm_per_km, row.x_ohm_per_km)  # ohm/km
        y_shunt = complex(_or(row.g_us_per_km, 0.0) * 1e-6, row.c_nf_per_km * 1e-9 * omega)  # S/km
        ampacity = _or(row.max_i_ka * 1e3, None)  # A
        line_type = _PP_LINE_TYPES.get(row.type)
        section = _or(getattr(row, "q_mm2", math.nan), None)  # mm²
        if section is None and not pd.isna(row.std_type):
            # pandapower does not copy the informative cross-section of std types to the line table
            section = _or(pp_net.std_types["line"].get(row.std_type, {}).get("q_mm2"), None)
        values = (z_line, y_shunt, ampacity, line_type, section)
        parameters = params_by_values.get(values)
        if parameters is None:
            params_id = _unique_id(str(_or(row.std_type, row.Index)), used_params_ids)
            parameters = rlfs.LineParameters(
                id=params_id, z_line=z_line, y_shunt=y_shunt, ampacity=ampacity, line_type=line_type, section=section
            )
            params_by_values[values] = parameters
        geometry = None if pd.isna(row.geo) else shp.from_geojson(row.geo)
        lines.append(
            rlfs.Line(
                id=line_id,
                bus1=rlfs_buses_by_pp_index[row.from_bus],
                bus2=rlfs_buses_by_pp_index[row.to_bus],
                parameters=parameters,
                length=row.length_km,
                max_loading=_or(getattr(row, "max_loading_percent", math.nan), 100.0) / 100,
                geometry=geometry,
            )
        )
    if skipped_open:
        warn_external(f"Lines with ids {skipped_open} have an open switch at one of their ends, they are ignored.")
    return lines


def _pp_vector_group(vector_group: Any, shift_degree: Any, tr_id: Id) -> str:
    """The rlfs vector group of a pandapower transformer, with the clock number of its phase shift."""
    vg = _or(vector_group, "")
    windings = vg.rstrip("0123456789")
    if pd.isna(shift_degree):
        clock = int(vg[len(windings) :] or 0)
    else:
        # pandapower uses the phase shift, not the vector group, in the load flow
        clock = round(shift_degree / 30)
        if not math.isclose(shift_degree, clock * 30):
            raise ValueError(f"Transformer {tr_id!r} has a phase shift of {shift_degree}°, not a multiple of 30°.")
        clock %= 12
    vg = f"{windings}{clock}"
    if vg not in rlfs.TransformerParameters.allowed_vector_groups:
        # The windings have no impact on the balanced model, only the phase shift does
        vg = f"Dyn{clock}" if clock % 2 else f"Yyn{clock}"
        if vg not in rlfs.TransformerParameters.allowed_vector_groups:
            raise ValueError(f"Transformer {tr_id!r} has an unsupported phase shift of {clock * 30}°.")
    return vg


def _pp_tap(row: Any) -> tuple[float, float] | None:
    """The rlfs tap and the LV impedance scaling of a pandapower transformer.

    Returns ``None`` if the transformer has an active tap changer that is not supported.
    """
    tap2_pos = getattr(row, "tap2_pos", math.nan)
    if not pd.isna(tap2_pos) and tap2_pos != _or(getattr(row, "tap2_neutral", math.nan), 0):
        return None
    if pd.isna(row.tap_pos) or pd.isna(row.tap_step_percent) or pd.isna(row.tap_side):
        return 1.0, 1.0  # pandapower ignores the tap in these cases
    tap_diff = row.tap_pos - _or(row.tap_neutral, 0)
    if tap_diff == 0:
        return 1.0, 1.0
    if _or(row.tap_changer_type, "Ratio") not in ("Ratio", "") or _or(row.tap_step_degree, 0) != 0:
        return None
    ratio = 1 + tap_diff * row.tap_step_percent / 100
    if row.tap_side == "hv":
        return 1 / ratio, 1.0
    if row.tap_side == "lv":
        # pandapower's series impedance is relative to the tapped LV rated voltage
        return ratio, ratio**2
    raise ValueError(f"Transformer {row.Index!r} has an unsupported tap_side: {row.tap_side!r}.")


def pp_trafos_to_rlfs(
    pp_net: pp.pandapowerNet, *, rlfs_buses_by_pp_index: dict[int, rlfs.Bus], use_name_as_id: bool
) -> list[rlfs.Transformer]:
    trafo = pp_net.trafo
    if use_name_as_id:
        _check_unique_names(trafo, "trafo")
    open_trafos = _open_switch_elements(pp_net, "t")
    params_by_values: dict[tuple, rlfs.TransformerParameters] = {}
    used_params_ids: set[str] = set()
    transformers: list[rlfs.Transformer] = []
    skipped_open: list[Id] = []
    unsupported_taps: list[Id] = []
    for row in trafo.itertuples():
        tr_id = _element_id(row, use_name_as_id=use_name_as_id)
        if row.Index in open_trafos:
            skipped_open.append(tr_id)
            continue
        tap_and_scale = _pp_tap(row)
        if tap_and_scale is None:
            unsupported_taps.append(tr_id)
            tap_and_scale = (1.0, 1.0)
        tap, z_scale = tap_and_scale
        sn = row.sn_mva * 1e6  # VA
        values = (
            _pp_vector_group(getattr(row, "vector_group", None), row.shift_degree, tr_id),  # vg
            row.vn_hv_kv * 1e3,  # uhv (V)
            row.vn_lv_kv * 1e3,  # ulv (V)
            sn,  # sn (VA)
            row.pfe_kw * 1e3,  # p0 (W)
            row.i0_percent / 100,  # i0
            row.vkr_percent / 100 * sn * z_scale,  # psc (W)
            row.vk_percent / 100 * z_scale,  # vsc
        )
        parameters = params_by_values.get(values)
        if parameters is None:
            vg, uhv, ulv, sn, p0, i0, psc, vsc = values
            parameters = rlfs.TransformerParameters.from_open_and_short_circuit_tests(
                id=_unique_id(str(_or(row.std_type, row.Index)), used_params_ids),
                vg=vg,
                uhv=uhv,
                ulv=ulv,
                sn=sn,
                p0=p0,
                i0=i0,
                psc=psc,
                vsc=vsc,
            )
            params_by_values[values] = parameters
        transformers.append(
            rlfs.Transformer(
                id=tr_id,
                bus_hv=rlfs_buses_by_pp_index[row.hv_bus],
                bus_lv=rlfs_buses_by_pp_index[row.lv_bus],
                parameters=parameters,
                tap=tap,
                max_loading=_or(getattr(row, "max_loading_percent", math.nan), 100.0) / 100,
            )
        )
    if skipped_open:
        warn_external(
            f"Transformers with ids {skipped_open} have an open switch at one of their ends, they are ignored."
        )
    if unsupported_taps:
        warn_external(
            f"Transformers with ids {unsupported_taps} have an unsupported tap changer (only one "
            f"'Ratio' tap changer without phase shift is supported), their tap is ignored."
        )
    return transformers


def pp_switches_to_rlfs(
    pp_net: pp.pandapowerNet, *, rlfs_buses_by_pp_index: dict[int, rlfs.Bus], use_name_as_id: bool, closed: bool
) -> list[rlfs.Switch]:
    """Convert the pandapower bus-bus switches with the given state ``closed``."""
    switch = pp_net.switch
    if use_name_as_id:
        _check_unique_names(switch, "switch")
    switches: list[rlfs.Switch] = []
    with_impedance: list[Id] = []
    for row in switch.itertuples():
        if row.et != "b" or bool(row.closed) != closed:
            continue  # Line and transformer switches are handled with their element
        bus1 = rlfs_buses_by_pp_index.get(row.bus)
        bus2 = rlfs_buses_by_pp_index.get(row.element)
        if bus1 is None or bus2 is None:
            continue
        switch_id = _element_id(row, use_name_as_id=use_name_as_id)
        if not math.isclose(_or(row.z_ohm, 0.0), 0.0, abs_tol=1e-8):
            with_impedance.append(switch_id)
        switches.append(rlfs.Switch(id=switch_id, bus1=bus1, bus2=bus2, closed=closed))
    if with_impedance:
        warn_external(
            f"Switches with ids {with_impedance} have a non-zero impedance, which is not supported. "
            f"They are converted to ideal switches."
        )
    return switches


def pp_loads_to_rlfs(
    pp_net: pp.pandapowerNet, *, rlfs_buses_by_pp_index: dict[int, rlfs.Bus], use_name_as_id: bool
) -> list[rlfs.PowerLoad]:
    load = pp_net.load
    if use_name_as_id:
        _check_unique_names(load, "load")
    loads: list[rlfs.PowerLoad] = []
    zip_loads: list[Id] = []
    for row in load.itertuples():
        load_id = _element_id(row, use_name_as_id=use_name_as_id)
        if any(getattr(row, col) != 0 for col in _PP_ZIP_COLUMNS):
            zip_loads.append(load_id)
        power = complex(row.p_mw, row.q_mvar) * 1e6  # VA
        loads.append(rlfs.PowerLoad(id=load_id, bus=rlfs_buses_by_pp_index[row.bus], power=power))
    if zip_loads:
        warn_external(f"ZIP loads with ids {zip_loads} are converted to constant-power loads.")
    return loads


def pp_ext_grids_to_rlfs(
    pp_net: pp.pandapowerNet, *, rlfs_buses_by_pp_index: dict[int, rlfs.Bus], use_name_as_id: bool
) -> list[rlfs.VoltageSource]:
    ext_grid = pp_net.ext_grid
    if use_name_as_id:
        _check_unique_names(ext_grid, "ext_grid")
    sources: list[rlfs.VoltageSource] = []
    for row in ext_grid.itertuples():
        bus = rlfs_buses_by_pp_index[row.bus]
        vn = bus._nominal_voltage
        assert vn is not None
        voltage = cmath.rect(row.vm_pu * vn, math.radians(row.va_degree))  # V
        sources.append(rlfs.VoltageSource(id=_element_id(row, use_name_as_id=use_name_as_id), bus=bus, voltage=voltage))
    return sources
