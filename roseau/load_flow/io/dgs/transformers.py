import logging

import shapely

from roseau.load_flow.exceptions import RoseauLoadFlowException, RoseauLoadFlowExceptionCode
from roseau.load_flow.io.dgs.constants import TRANSFORMER_TAP_SIDE
from roseau.load_flow.io.dgs.utils import DGSRow, DGSTable, parse_extra_rlf_data
from roseau.load_flow.models import Bus, Transformer, TransformerParameters
from roseau.load_flow.typing import Id

logger = logging.getLogger(__name__)


def compute_tap(typ_row: DGSRow, elm_row: DGSRow) -> float:
    """Compute the tap ratio of a transformer from its "TypTr2" and "ElmTr2" rows."""
    tap_side_code = typ_row.get("tap_side", 0)  # Tap Changer 1: at Side:HV:LV
    tap_side = TRANSFORMER_TAP_SIDE.get(tap_side_code)
    if tap_side is None:
        msg = f"tap_side={tap_side_code!r} of transformer type {typ_row.id!r} is not supported."
        logger.error(msg)
        raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DGS_NOT_SUPPORTED)
    nntap0 = typ_row.get("nntap0", 0)  # Tap Changer 1: Neutral Position
    delta = (elm_row["nntap"] - nntap0) * typ_row["dutap"] / 100
    # RLF's `tap` is always relative to the LV side; invert it when PowerFactory's tap changer is on the HV side.
    return 1.0 + delta if tap_side == "LV" else 1.0 / (1.0 + delta)


#
# DGS -> RLF
#
def typ_tr2_to_tp[TP: TransformerParameters](typ_tr: DGSTable, tr_params: dict[str, TP], tp_class: type[TP]) -> None:
    """Generate transformer parameters from the "TypTr2" table.

    Args:
        typ_tr:
            The "TypTr2" table containing transformer parameters data.

        tr_params:
            The dictionary to store the parameters into indexed by the type's FID.

        tp_class:
            The class of the parameters, of the multi-phase or of the single-line package.
    """
    for fid, row in typ_tr.items():
        whv = row["tr2cn_h"]  # Vector Group: HV-Side
        wlv = row["tr2cn_l"]  # Vector Group: LV-Side
        clock = row["nt2ag"]  # Vector Group: Phase Shift
        vg = f"{whv}{wlv.lower()}{clock}"
        uhv = row["utrn_h"] * 1e3  # Phase-to-phase nominal voltage of the HV side (kV -> V)
        ulv = row["utrn_l"] * 1e3  # Phase-to-phase nominal voltage of the LV side (kV -> V)
        sn = row["strn"] * 1e6  # The nominal power of the transformer (MVA -> VA)
        p0 = row["pfe"] * 1e3  # Losses during off-load test (kW -> W)
        i0 = row["curmg"] / 100  # Current during off-load test (% -> ratio)
        extra_data = parse_extra_rlf_data(row.get("desc:0"))
        z20, ym0 = tp_class._compute_pwf_zero_sequence(
            vg=vg,
            uhv=uhv,
            ulv=ulv,
            sn=sn,
            p0=p0,
            i0=i0,
            uk0=(row.get("uk0tr") or 0.0) / 100,  # Zero-sequence short-circuit voltage (% -> ratio)
            ur0=(row.get("ur0tr") or 0.0) / 100,  # Real part of uk0 (% -> ratio)
            zx0=row.get("zx0hl_n") or 0.0,  # Zero-sequence magnetizing impedance / uk0
            rtox0=row.get("rtox0_n") or 0.0,  # Its R/X ratio
            ignore_delta_zx0="core" not in extra_data,
        )
        tr_params[fid] = tp_class.from_open_and_short_circuit_tests(
            id=row.id,
            vg=vg,
            uhv=uhv,
            ulv=ulv,
            sn=sn,
            p0=p0,
            i0=i0,
            psc=row["pcutr"] * 1e3,  # Losses during short-circuit test (kW -> W)
            vsc=row["uktr"] / 100,  # Voltages on LV side during short-circuit test (% -> ratio)
            fn=row["frnom"],  # Nominal frequency (Hz)
            z20=z20,
            ym0=ym0,
            manufacturer=row.get("manuf"),
            **extra_data,
        )


def elm_tr2_to_transformers(
    elm_tr: DGSTable,
    transformers: dict[Id, Transformer],
    cubicle_buses: dict[str, Bus],
    typ_tr: DGSTable,
    tr_params: dict[str, TransformerParameters],
) -> None:
    """Generate the transformers of the network.

    Args:
        elm_tr:
            The "ElmTr2" table containing the transformer data.

        transformers:
            The dictionary to store the transformers into.

        cubicle_buses:
            The dictionary of the buses indexed by the FID of their cubicles.

        typ_tr:
            The "TypTr2" table containing the tap changers data.

        tr_params:
            The dictionary of all transformers parameters indexed by their FID.
    """
    for row in elm_tr.values():
        idx = row.id
        type_id = row["typ_id"]  # FID of the transformer type
        if type_id not in tr_params:
            msg = f"typ_id {type_id!r} of transformer {idx!r} was not found in the 'TypTr2' table"
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DGS_BAD_TYPE_ID)
        bus_hv = cubicle_buses[row["bushv"]]
        bus_lv = cubicle_buses[row["buslv"]]
        # petersen = row["cpeter_l"]  # Petersen coil
        # z_gnd = row["re0tr_l"] + 1j * row["xe0tr_l"]  # Grounding impedance
        # Transformers do not have geometries, use the buses
        geometry = (
            shapely.LineString([bus_hv.geometry, bus_lv.geometry]).centroid  # type: ignore
            if bus_hv.geometry is not None and bus_lv.geometry is not None
            else None
        )
        transformers[idx] = Transformer(
            id=idx,
            bus_hv=bus_hv,
            bus_lv=bus_lv,
            parameters=tr_params[type_id],
            tap=compute_tap(typ_tr[type_id], row),
            max_loading=row.get("maxload", 100) / 100,
            geometry=geometry,
        )
