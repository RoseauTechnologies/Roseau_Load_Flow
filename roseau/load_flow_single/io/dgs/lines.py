import logging
import math
from collections.abc import Iterable, Iterator

from roseau.load_flow.exceptions import RoseauLoadFlowException, RoseauLoadFlowExceptionCode
from roseau.load_flow.io.dgs.constants import (
    INSULATORS,
    INSULATORS_REVERSE,
    LINE_TYPES,
    LINE_TYPES_REVERSE,
    MATERIALS,
    MATERIALS_REVERSE,
)
from roseau.load_flow.io.dgs.utils import (
    DGSData,
    DGSRow,
    DGSTable,
    get_id_to_fid_map,
    gps_coords_to_linestring,
    linestring_to_gps_coords,
)
from roseau.load_flow.typing import Id
from roseau.load_flow.utils import warn_external
from roseau.load_flow_single.io.dgs.pwf import STA_CUBIC_FID_INDEX, STA_CUBIC_OBJ_ID_INDEX
from roseau.load_flow_single.models import Bus, Line, LineParameters

logger = logging.getLogger(__name__)


#
# DGS -> RLF
#
def typ_lne_to_lp(typ_lne: DGSTable, line_params: dict[str, LineParameters]) -> None:
    """Generate line parameters from the "TypLne" table.

    Args:
        typ_lne:
            The "TypLne" table containing line parameters data.

        line_params:
            The dictionary to store the line parameters into indexed by the type's FID.
    """
    for fid, row in typ_lne.items():
        name = row["loc_name"]
        type_id = row.id
        if (n := row["nlnph"]) != 3:
            msg = f"Only 3 phase line are supported. Line type with FID={fid!r} and loc_name={name!r} has {n} phases."
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DGS_BAD_PHASE_NUMBER)

        # Only the positive sequence impedance and admittance are used
        z_line = complex(row["rline"], row["xline"])
        y_shunt = complex(row["gline"], row["bline"]) * 1e-6

        # Optional fields
        sline = row.get("sline")
        ampacity = sline * 1e3 if sline is not None else None
        line_type = LINE_TYPES.get(row.get("cohl_"))
        material = MATERIALS.get(row.get("mlei"))
        insulator = INSULATORS.get(row.get("imiso"))
        # Sometimes the section is zero!! replace by None in this case
        section = row.get("qurs") or None

        lp = LineParameters(
            id=type_id,
            z_line=z_line,
            y_shunt=y_shunt,
            ampacity=ampacity,
            line_type=line_type,
            material=material,
            insulator=insulator,
            section=section,
        )
        line_params[fid] = lp


def typ_lne_from_elm_lne_to_lp(row: DGSRow, line_params: dict[str, LineParameters]) -> LineParameters:
    """Generate line parameters for a certain line.

    Args:
        row:
            The row of the line in the "ElmLne" table.

        line_params:
            The dictionary to store the line parameters into.

    Returns:
        The generated line parameters.
    """
    lne_id = row.id

    # Get a unique ID for the line parameters (contains the ID of the line)
    typ_id = f"line {lne_id!r}"
    i = 1
    while typ_id in line_params:
        typ_id = f"line {lne_id!r} ({i})"
        i += 1

    # Get the type of the line (overhead, underground)
    line_type = LINE_TYPES.get(row.get("inAir"))

    # Get the cross-sectional area (mm²)
    # Sometimes it is zero!! replace by None in this case
    section = row.get("crosssec") or None

    # Get the impedance and admittance matrices
    required_fields = ("X1", "R1", "G1", "B1")
    missing_fields = tuple(f for f in required_fields if row.get(f) is None)
    if missing_fields:
        msg = f"Lines with no 'typ_id' must define {required_fields}. Line {lne_id!r} is missing {missing_fields}."
        logger.error(msg)
        raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DGS_MISSING_REQUIRED_DATA)
    length = row["dline"]  # km
    # Only the positive sequence impedance and admittance are used
    z_line = (row["R1"] + 1j * row["X1"]) / length  # Ω/km
    y_shunt = (row["G1"] + 1j * row["B1"]) / length * 1e-6  # µS/km -> S/km

    lp = LineParameters(id=typ_id, z_line=z_line, y_shunt=y_shunt, line_type=line_type, section=section)

    return lp


def elm_lne_to_lines(
    elm_lne: DGSTable,
    lines: dict[Id, Line],
    cubicle_buses: dict[str, Bus],
    line_params: dict[str, LineParameters],
) -> None:
    """Generate the lines of the network.

    Args:
        elm_lne:
            The "ElmLne" table containing the line data.

        lines:
            The dictionary to store the lines into.

        cubicle_buses:
            The dictionary of the buses indexed by the FID of their cubicles.

        line_params:
            The dictionary of all lines parameters indexed by their FID. If the line does not define
            a type Id, a line parameters object will be created and stored in this dictionary.
    """
    for row in elm_lne.values():
        line_id = row.id
        typ_id = row["typ_id"]  # FID of the line type
        bus1 = cubicle_buses[row["bus1"]]
        bus2 = cubicle_buses[row["bus2"]]
        length = row["dline"]

        if typ_id in line_params:
            lp = line_params[typ_id]
        elif typ_id is None:  # Missing line type, generate a new one
            lp = typ_lne_from_elm_lne_to_lp(row=row, line_params=line_params)
        else:
            msg = f"typ_id {typ_id!r} of line {line_id!r} was not found in the 'type_lne' table"
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DGS_BAD_TYPE_ID)
        geometry = gps_coords_to_linestring(row)
        lines[line_id] = Line(
            id=line_id,
            bus1=bus1,
            bus2=bus2,
            length=length,
            parameters=lp,
            max_loading=row.get("maxload", 100) / 100,
            geometry=geometry,
        )


#
# RLF -> DGS
#
def lp_to_typ_lne(
    line_params: Iterable[LineParameters],
    lp_uns: Iterable[set[float]],
    fid_counter: Iterator[str],
) -> DGSData:
    """Generate the "TypLne" table from line parameters.

    Args:
        line_params:
            An iterable of line parameters and their nominal voltage to convert to the table.

        lp_uns:
            An iterable of sets of nominal voltages of the buses connected to the lines of each line
            parameters in the line_params iterable.

        fid_counter:
            An iterator to generate unique FIDs.

    Returns:
        The "TypLne" table.
    """
    attributes: list[str] = [
        "FID",  # Unique identifier for DGS file
        "OP",  # Operation (C=create, U=update, D=delete, M=merge, I=ignore)
        "loc_name",  # Name
        "fold_id",  # In Folder
        "uline",  # Rated Voltage in kV
        "sline",  # Rated Current in kA
        "InomAir",  # Rated Current (in air) in kA
        "mlei",  # Parameters per Length 1,2-Sequence: Conductor Material
        "cohl_",  # Cable / OHL:Cable:Overhead Line
        "systp",  # System Type:AC:DC
        "nlnph",  # Phases:1:2:3
        "nneutral",  # Number of Neutrals:0:1
        "frnom",  # Nominal Frequency in Hz
        "rline",  # Parameters per Length 1,2-Sequence: AC-Resistance R'(20°C) in Ohm/km
        "xline",  #  Parameters per Length 1,2-Sequence: Reactance X' in Ohm/km
        "lline",  #  Parameters per Length 1,2-Sequence: Inductance L' in mH/km
        "rline0",  #  Parameters per Length Zero Sequence: AC-Resistance R0' in Ohm/km
        "xline0",  #  Parameters per Length Zero Sequence: Reactance X0' in Ohm/km
        "lline0",  #  Parameters per Length Zero Sequence: Inductance L0' in mH/km
        "rnline",  #  Parameters per Length, Neutral: AC-Resistance Rn' in Ohm/km
        "xnline",  #  Parameters per Length, Neutral: Reactance Xn' in Ohm/km
        "lnline",  #  Parameters per Length, Neutral: Inductance Ln' in mH/km
        "rpnline",  #  Parameters per Length, Phase-Neutral Coupling: AC-Resistance Rpn' in Ohm/km
        "xpnline",  #  Parameters per Length, Phase-Neutral Coupling: Reactance Xpn' in Ohm/km
        "lpnline",  #  Parameters per Length, Phase-Neutral Coupling: Inductance Lpn' in mH/km
        "bline",  #  Parameters per Length 1,2-Sequence: Susceptance B' in uS/km
        "cline",  #  Parameters per Length 1,2-Sequence: Capacitance C' in uF/km
        "tline",  #  Parameters per Length 1,2-Sequence: Ins. Factor
        "gline",  #  Parameters per Length 1,2-Sequence: Conductance G' in uS/km
        "bline0",  #  Parameters per Length Zero Sequence: Susceptance B0' in uS/km
        "cline0",  #  Parameters per Length Zero Sequence: Capacitance C0' in uF/km
        "gline0",  #  Parameters per Length Zero Sequence: Conductance G0' in uS/km
        "bnline",  #  Parameters per Length, Neutral: Susceptance Bn' in uS/km
        "cnline",  #  Parameters per Length, Neutral: Capacitance Cn' in uF/km
        "bpnline",  #  Parameters per Length, Phase-Neutral Coupling: Susceptance Bpn' in uS/km
        "cpnline",  #  Parameters per Length, Phase-Neutral Coupling: Capacitance Cpn' in uF/km
        "imiso",  # Cable Design Parameter: Insulation Material:PVC:XLPE:Mineral:Paper:EPR
        "qurs",  # Nominal Cross Section in mm^2
        "shins",  # Cable Design Parameter With Sheath: Sheath Insulation Material
        "shtyp",  # Cable Design Parameter With Sheath: Sheath Type:Non-Metallic:Metallic
        "fr_sheath",  # Cable Design Parameter: With Sheath
    ]
    values: list[list[str | float | None]] = []
    frnom = 50  # Nominal Frequency in Hz
    omega = 2 * math.pi * frnom
    for lp, uns in zip(line_params, lp_uns, strict=True):
        if len(uns) == 0:
            uline = 0.0
            warn_external(
                f"Cannot determine the nominal voltage of line parameters {lp.id!r} because buses "
                f"connected to its lines do not define a nominal voltage."
            )
        elif len(uns) > 1:
            uline = max(uns)
            warn_external(
                f"Line parameters {lp.id!r} has line that are connected to buses with different "
                f"nominal voltages {sorted(uns)}. This may cause errors in the load flow "
                f"calculation in PowerFactory. Choosing {uline} V as the nominal voltage."
            )
        else:
            uline = next(iter(uns))

        sline = lp._ampacity / 1e3 if lp._ampacity is not None else None
        mlei = MATERIALS_REVERSE.get(lp._material) if lp._material is not None else None
        cohl_ = LINE_TYPES_REVERSE.get(lp._line_type) if lp._line_type is not None else None
        imiso = INSULATORS_REVERSE.get(lp._insulator) if lp._insulator is not None else ""
        rline = lp._z_line.real  # Ohm/km
        xline = lp._z_line.imag  # Ohm/km
        gline = lp._y_shunt.real * 1e6  # µS/km
        bline = lp._y_shunt.imag * 1e6  # µS/km
        lline = xline / omega * 1e3  # mH/km
        cline = bline / omega  # uF/km

        typ_lne = [
            next(fid_counter),  # FID
            "C",  # OP
            lp.id,  # loc_name
            None,  # fold_id
            uline,  # uline
            sline,  # sline
            sline,  # InomAir
            mlei,  # mlei
            cohl_,  # cohl_
            0,  # systp
            3,  # nlnph
            0,  # nneutral
            frnom,  # frnom
            rline,  # rline
            xline,  # xline
            lline,  # lline
            0,  # rline0
            0,  # xline0
            0,  # lline0
            0,  # rnline
            0,  # xnline
            0,  # lnline
            0,  # rpnline
            0,  # xpnline
            0,  # lpnline
            bline,  # bline
            cline,  # cline
            0,  # tline
            gline,  # gline
            0,  # bline0
            0,  # cline0
            0,  # gline0
            0,  # bnline
            0,  # cnline
            0,  # bpnline
            0,  # cpnline
            imiso,  # imiso
            lp._section or 0,  # qurs
            0,  # shins
            0,  # shtyp
            0,  # fr_sheath
        ]
        values.append(typ_lne)
    return {"Attributes": attributes, "Values": values}


def lines_to_elm_lne(
    lines: Iterable[Line],
    typ_lne: DGSData,
    fid_counter: Iterator[str],
    sta_cubic: dict[Id, tuple[list, list]],
    fold_id: str,
) -> DGSData:
    attributes: list[str] = [
        "FID",  # Unique identifier for DGS file
        "OP",  # Operation (C=create, U=update, D=delete, M=merge, I=ignore)
        "loc_name",  # Name
        "fold_id",  # In Folder
        "typ_id",  # Type in TypLne,TypTow,TypGeo,TypCabsys
        "inAir",  # Parameters: Laying:Ground:Air
        # "crosssec",  # Cross Section in mm^2
        "bus1",  # Terminal i in StaCubic
        "bus2",  # Terminal j in StaCubic
        "dline",  # Parameters: Length of Line in km
        "nlnum",  # Number of: parallel Lines
        "maxload",  # Maximum Loading in %
    ]
    gps_attributes: dict[str, None] = {}  # dict keys used as an ordered set
    values: list[list[str | float | None]] = []

    typ_fid_by_id = get_id_to_fid_map(typ_lne)

    for line in lines:
        fid = next(fid_counter)
        typ_id = typ_fid_by_id[line.parameters.id]
        laying = LINE_TYPES_REVERSE.get(line.parameters._line_type) if line.parameters._line_type is not None else None
        # crosssec = line.parameters._section or 0
        cubic1, cubic2 = sta_cubic[line.id]
        cubic1[STA_CUBIC_OBJ_ID_INDEX] = fid
        cubic2[STA_CUBIC_OBJ_ID_INDEX] = fid
        gps_coords = linestring_to_gps_coords(line.geometry)
        gps_attributes.update(dict.fromkeys(gps_coords))

        values.append(
            [
                fid,  # FID
                "C",  # OP
                line.id,  # loc_name
                fold_id,  # fold_id
                typ_id,  # typ_id
                laying,  # inAir
                # crosssec,  # crosssec
                cubic1[STA_CUBIC_FID_INDEX],  # bus1
                cubic2[STA_CUBIC_FID_INDEX],  # bus2
                line._length,  # dline
                1,  # nlnum
                line._max_loading * 100,  # maxload (percent)
                *gps_coords.values(),
            ]
        )
    attributes.extend(gps_attributes.keys())
    return {"Attributes": attributes, "Values": values}
