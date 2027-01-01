"""
This module is not for public use.

Use the `ElectricalNetwork.from_dgs_file` method to read a network from a dgs file.
"""

import logging
from collections.abc import Mapping
from functools import partial
from typing import TYPE_CHECKING, Any

import pyproj

from roseau.load_flow.io.dgs.transformers import typ_tr2_to_tp
from roseau.load_flow.io.dgs.utils import (
    DGSData,
    FIDCounter,
    check_typ_lne,
    check_typ_tr2,
    get_id_to_fid_map,
    iter_dgs_values,
    parse_dgs_version,
    parse_elm_net,
    read_dgs_table,
)
from roseau.load_flow.typing import Id, JsonDict
from roseau.load_flow.utils import warn_external
from roseau.load_flow_single.io.common import NetworkElements
from roseau.load_flow_single.io.dgs.buses import buses_to_elm_term, elm_term_to_buses
from roseau.load_flow_single.io.dgs.lines import elm_lne_to_lines, lines_to_elm_lne, lp_to_typ_lne, typ_lne_to_lp
from roseau.load_flow_single.io.dgs.loads import elm_lod_all_to_loads, loads_to_elm_lod
from roseau.load_flow_single.io.dgs.pwf import (
    STA_CUBIC_ATTRIBUTES,
    add_sta_cubic_value,
    create_graphic_net,
    create_grid,
    create_study_case,
)
from roseau.load_flow_single.io.dgs.regulators import (
    regulators_to_elm_voltreg,
    rp_to_typ_voltreg,
    voltreg_to_regulators,
)
from roseau.load_flow_single.io.dgs.sources import elm_xnet_to_sources, sources_to_elm_xnet
from roseau.load_flow_single.io.dgs.switches import elm_coup_to_switches, switches_to_elm_coup
from roseau.load_flow_single.io.dgs.transformers import (
    elm_tr2_to_transformers,
    tp_to_typ_tr2,
    transformers_to_elm_tr2,
)
from roseau.load_flow_single.models import (
    Bus,
    Line,
    LineParameters,
    Load,
    RegulatorParameters,
    Switch,
    Transformer,
    TransformerParameters,
    VoltageRegulator,
    VoltageSource,
)

if TYPE_CHECKING:
    from roseau.load_flow_single.network import ElectricalNetwork

logger = logging.getLogger(__name__)


def network_from_dgs(data: Mapping[str, Any], /, use_name_as_id: bool = False) -> NetworkElements:
    """Create the electrical elements from a JSON file in DGS format.

    Args:
        data:
            The dictionary containing the network DGS data.

        use_name_as_id:
            If True, use the name of the elements (the ``loc_name`` field) as their id. Otherwise,
            use the id from the DGS file (the ``FID`` field). Only use if you are sure the names are
            unique. Default is False.

    Returns:
        The elements of the network.
    """
    parse_dgs_version(data)

    # Create tables from JSON file
    # Every table is indexed by FID, the IDs of the rows are their FID or their loc_name
    read_table = partial(read_dgs_table, data, use_name_as_id=use_name_as_id)
    sta_cubic = read_dgs_table(data, "StaCubic", required=True)  # Cubicles, never identified by their names
    typ_lne = read_table("TypLne")  # Line types
    typ_tr2 = read_table("TypTr2")  # Transformer types
    typ_voltreg = read_table("TypVoltreg")  # Step-voltage regulator types
    elm_term = read_table("ElmTerm", required=True)  # Terminals (buses)
    elm_xnet = read_table("ElmXnet", required=True)  # External sources
    elm_tr = read_table("ElmTr2")  # Transformers
    elm_voltreg = read_table("ElmVoltreg")  # Step-voltage regulators
    elm_coup = read_table("ElmCoup")  # Switches
    elm_lne = read_table("ElmLne")  # Lines
    elm_lod_lv = read_table("ElmLodLV")  # LV loads
    elm_lod_mv = read_table("ElmLodmv")  # MV loads
    elm_lod = read_table("ElmLod")  # General loads
    elm_gen_stat = read_table("ElmGenStat")  # Generators
    elm_pv_sys = read_table("ElmPvsys")  # LV generators
    # Get the name and frequency of the network
    name, _frnom = parse_elm_net(data)

    # ElectricalNetwork elements
    buses: dict[str, Bus] = {}  # key is the FID
    sources: dict[Id, VoltageSource] = {}
    loads: dict[Id, Load] = {}
    lines: dict[Id, Line] = {}
    transformers: dict[Id, Transformer] = {}
    switches: dict[Id, Switch] = {}
    regulators: dict[Id, VoltageRegulator] = {}

    # Buses
    elm_term_to_buses(elm_term=elm_term, buses=buses)
    # The elements reference their buses through cubicles
    cubicle_buses = {fid: buses[row["cterm"]] for fid, row in sta_cubic.items() if row["cterm"] in buses}

    # Sources
    elm_xnet_to_sources(elm_xnet=elm_xnet, sources=sources, cubicle_buses=cubicle_buses)

    # Loads
    for table, factor, load_type in (
        (elm_lod, 1e6, "General"),
        (elm_lod_mv, 1e6, "MV"),
        (elm_lod_lv, 1e3, "LV"),
        (elm_pv_sys, 1e3, "PV"),
        (elm_gen_stat, 1e6, "GenStat"),
    ):
        elm_lod_all_to_loads(
            elm_lod=table, loads=loads, cubicle_buses=cubicle_buses, factor=factor, load_type=load_type
        )

    # Lines
    if elm_lne:
        check_typ_lne(typ_lne)
        line_params: dict[str, LineParameters] = {}  # key is the FID
        typ_lne_to_lp(typ_lne=typ_lne, line_params=line_params)
        elm_lne_to_lines(elm_lne=elm_lne, lines=lines, cubicle_buses=cubicle_buses, line_params=line_params)

    # Transformers
    if elm_tr:
        check_typ_tr2(typ_tr2)
        tr_params: dict[str, TransformerParameters] = {}  # key is the FID
        typ_tr2_to_tp(typ_tr=typ_tr2, tr_params=tr_params, tp_class=TransformerParameters)
        elm_tr2_to_transformers(
            elm_tr=elm_tr, transformers=transformers, cubicle_buses=cubicle_buses, typ_tr=typ_tr2, tr_params=tr_params
        )

    # Switches
    elm_coup_to_switches(elm_coup=elm_coup, switches=switches, cubicle_buses=cubicle_buses)

    # Voltage regulators
    voltreg_to_regulators(
        typ_voltreg=typ_voltreg,
        elm_voltreg=elm_voltreg,
        regulators=regulators,
        cubicle_buses=cubicle_buses,
    )

    return {
        "buses": {bus.id: bus for bus in buses.values()},
        "lines": lines,
        "transformers": transformers,
        "switches": switches,
        "loads": loads,
        "sources": sources,
        "regulators": regulators,
        "name": name,
        "crs": "EPSG:4326",
    }


def network_to_dgs(en: "ElectricalNetwork") -> JsonDict:
    fid_counter = FIDCounter()
    general: JsonDict = {
        "Attributes": ["FID", "Descr", "Val"],
        "Values": [
            [next(fid_counter), "Version", "7.0"],
            [next(fid_counter), "Source", "RLF"],
        ],
    }

    # PowerFactory data
    int_case = create_study_case(fid_counter)
    int_grf_net = create_graphic_net(fid_counter)
    grf_net_fid: str = next(iter_dgs_values(int_grf_net, "FID"))
    elm_net = create_grid(fid_counter, grf_net_fid, en.name)
    net_fid: str = next(iter_dgs_values(elm_net, "FID"))

    # Buses
    # A wye regulator carries its neutral through both terminals.
    neutral_buses = {
        bus.id for rg in en.regulators.values() if rg.parameters.config == "wye" for bus in (rg.bus1, rg.bus2)
    }
    elm_term = buses_to_elm_term(
        en.buses.values(), fid_counter=fid_counter, fold_id=net_fid, neutral_buses=neutral_buses
    )
    term_fid_by_id = get_id_to_fid_map(elm_term)

    # Types
    ln_params: list[LineParameters] = []
    ln_params_uns: list[set[float]] = []
    tr_params: list[TransformerParameters] = []
    for ln in en.lines.values():
        un = (
            ln.bus1._nominal_voltage / 1e3  # V to kV
            if ln.bus1._nominal_voltage is not None
            else ln.bus2._nominal_voltage / 1e3  # V to kV
            if ln.bus2._nominal_voltage is not None
            else None
        )
        if ln.parameters in ln_params:
            if un is not None:
                idx = ln_params.index(ln.parameters)
                ln_params_uns[idx].add(un)
        else:
            ln_params.append(ln.parameters)
            uns = {un} if un is not None else set()
            ln_params_uns.append(uns)
    for tr in en.transformers.values():
        if tr.parameters in tr_params:
            continue
        tr_params.append(tr.parameters)
    typ_lne = lp_to_typ_lne(ln_params, ln_params_uns, fid_counter)
    typ_tr2 = tp_to_typ_tr2(tr_params, fid_counter)
    rg_params: list[RegulatorParameters] = []
    for rg in en.regulators.values():
        if rg.parameters not in rg_params:
            rg_params.append(rg.parameters)
    typ_voltreg = rp_to_typ_voltreg(rg_params, fid_counter)

    # Elements and their static cubics (order matters)
    sta_cubic: DGSData = {"Attributes": STA_CUBIC_ATTRIBUTES[:], "Values": []}
    lne_sta_cubic = {
        ln.id: (
            add_sta_cubic_value(term_fid_by_id[ln.bus1.id], 0, "abc", fid_counter, sta_cubic),
            add_sta_cubic_value(term_fid_by_id[ln.bus2.id], 1, "abc", fid_counter, sta_cubic),
        )
        for ln in en.lines.values()
    }
    tr2_sta_cubic = {
        tr.id: (
            add_sta_cubic_value(term_fid_by_id[tr.bus_hv.id], 0, "abc", fid_counter, sta_cubic),
            add_sta_cubic_value(term_fid_by_id[tr.bus_lv.id], 1, "abc", fid_counter, sta_cubic),
        )
        for tr in en.transformers.values()
    }
    coup_sta_cubic = {
        sw.id: (
            add_sta_cubic_value(term_fid_by_id[sw.bus1.id], 0, "abc", fid_counter, sta_cubic),
            add_sta_cubic_value(term_fid_by_id[sw.bus2.id], 1, "abc", fid_counter, sta_cubic),
        )
        for sw in en.switches.values()
    }
    voltreg_sta_cubic = {}
    for rg in en.regulators.values():
        phases = "abcN" if rg.parameters.config == "wye" else "abc"
        voltreg_sta_cubic[rg.id] = (
            add_sta_cubic_value(term_fid_by_id[rg.bus1.id], 0, phases, fid_counter, sta_cubic),
            add_sta_cubic_value(term_fid_by_id[rg.bus2.id], 1, phases, fid_counter, sta_cubic),
        )
    xnet_sta_cubic = {
        src.id: add_sta_cubic_value(term_fid_by_id[src.bus.id], 0, "abc", fid_counter, sta_cubic)
        for src in en.sources.values()
    }
    lod_sta_cubic = {
        ld.id: add_sta_cubic_value(term_fid_by_id[ld.bus.id], 0, "abc", fid_counter, sta_cubic)
        for ld in en.loads.values()
    }

    elm_lne = lines_to_elm_lne(
        en.lines.values(), typ_lne, fid_counter=fid_counter, sta_cubic=lne_sta_cubic, fold_id=net_fid
    )
    elm_tr2 = transformers_to_elm_tr2(
        en.transformers.values(), typ_tr2, fid_counter=fid_counter, sta_cubic=tr2_sta_cubic, fold_id=net_fid
    )
    elm_coup = switches_to_elm_coup(en.switches.values(), fid_counter=fid_counter, sta_cubic=coup_sta_cubic)
    elm_voltreg = regulators_to_elm_voltreg(
        en.regulators.values(), typ_voltreg, fid_counter=fid_counter, sta_cubic=voltreg_sta_cubic, fold_id=net_fid
    )
    elm_xnet = sources_to_elm_xnet(
        en.sources.values(), fid_counter=fid_counter, sta_cubic=xnet_sta_cubic, fold_id=net_fid
    )
    elm_lod = loads_to_elm_lod(en.loads.values(), fid_counter=fid_counter, sta_cubic=lod_sta_cubic)

    if en.crs is not None and not pyproj.CRS(en.crs).equals("EPSG:4326"):
        warn_external(
            f"Power factory only supports GPS coordinates that operate on the WGS84 datum "
            f"(EPSG:4326) while your network {en.name!r} has crs {en.crs!r}. Please convert the "
            f"geometries to GPS coordinates and set en.crs to 'EPSG:4326' before exporting to DGS."
        )

    # The regulator tables are only written when the network has regulators
    has_regulators = bool(en.regulators)
    return {
        "General": general,
        "IntCase": int_case,
        "IntGrfnet": int_grf_net,
        "ElmNet": elm_net,
        "TypLne": typ_lne,
        "TypTr2": typ_tr2,
        **({"TypVoltreg": typ_voltreg} if has_regulators else {}),
        "ElmTerm": elm_term,
        "StaCubic": sta_cubic,
        "ElmLne": elm_lne,
        "ElmCoup": elm_coup,
        "ElmTr2": elm_tr2,
        **({"ElmVoltreg": elm_voltreg} if has_regulators else {}),
        "ElmXnet": elm_xnet,
        "ElmLod": elm_lod,
    }
