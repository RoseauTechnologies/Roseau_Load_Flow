import logging

from roseau.load_flow.exceptions import RoseauLoadFlowException, RoseauLoadFlowExceptionCode
from roseau.load_flow.io.dgs.constants import INSULATORS, LINE_TYPES, MATERIALS
from roseau.load_flow.io.dgs.utils import DGSRow, DGSTable, gps_coords_to_linestring
from roseau.load_flow.models import Bus, Ground, Line, LineParameters
from roseau.load_flow.typing import Id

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
    # TODO: Maybe add the section of the neutral
    for fid, row in typ_lne.items():
        name = row["loc_name"]
        type_id = row.id
        # TODO: use the detailed phase information instead of n
        nneutral = row["nneutral"]
        n = row["nlnph"] + nneutral
        if n not in (3, 4):
            msg = (
                f"The number of phases ({n}) of line type with FID={fid!r} and loc_name={name!r} "
                f"cannot be handled, it should be 3 or 4."
            )
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DGS_BAD_PHASE_NUMBER)

        z_line, y_shunt = LineParameters._sym_to_zy(
            type_id,
            z0=complex(row["rline0"], row["xline0"]),
            z1=complex(row["rline"], row["xline"]),
            y0=complex(row["gline0"], row["bline0"]) * 1e-6,
            y1=complex(row["gline"], row["bline"]) * 1e-6,
            zn=complex(row["rnline"], row["xnline"]) if nneutral else None,
            zpn=complex(row["rpnline"], row["xpnline"]) if nneutral else None,
            bn=(row["bnline"] * 1e-6) if nneutral else None,
            bpn=(row["bpnline"] * 1e-6) if nneutral else None,
        )

        actual_n = z_line.shape[0]
        if actual_n > n:  # 4x4 matrix while a 3x3 matrix was expected
            # Extract the 3x3 underlying matrix
            z_line = z_line[:n, :n]
            y_shunt = y_shunt[:n, :n]
        elif actual_n == n:
            # Everything ok
            pass
        else:
            # Something unexpected happened
            msg = (
                f"A {n}x{n} impedance matrix was expected for the line type with FID={fid!r} and "
                f"loc_name={name!r} but a {actual_n}x{actual_n} matrix was generated."
            )
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DGS_BAD_PHASE_NUMBER)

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
            ampacities=ampacity,
            line_type=line_type,
            materials=material,
            insulators=insulator,
            sections=section,
        )
        line_params[fid] = lp


def typ_lne_from_elm_lne_to_lp(row: DGSRow, phases: str, line_params: dict[str, LineParameters]) -> LineParameters:
    """Generate line parameters for a certain line.

    Args:
        row:
            The row of the line in the "ElmLne" table.

        phases:
            The phases of the line.

        line_params:
            The dictionary to store the line parameters into.

    Returns:
        The generated line parameters.
    """
    line_id = row.id

    # Get a unique ID for the line parameters (contains the ID of the line)
    typ_id = f"line {line_id!r}"
    i = 1
    while typ_id in line_params:
        typ_id = f"line {line_id!r} ({i})"
        i += 1

    # Get the type of the line (overhead, underground)
    line_type = LINE_TYPES.get(row.get("inAir"))

    # Get the cross-sectional area (mm²)
    # Sometimes it is zero!! replace by None in this case
    section = row.get("crosssec") or None
    # TODO The section of the neutral?

    # Get the impedance and admittance matrices
    required_fields = ("R0", "X0", "X1", "R1", "G0", "B0", "G1", "B1")
    missing_fields = tuple(f for f in required_fields if row.get(f) is None)
    if missing_fields:
        msg = f"Lines with no 'typ_id' must define {required_fields}. Line {line_id!r} is missing {missing_fields}."
        logger.error(msg)
        raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DGS_MISSING_REQUIRED_DATA)
    length = row["dline"]  # km
    z0 = (row["R0"] + 1j * row["X0"]) / length  # Ω/km
    z1 = (row["R1"] + 1j * row["X1"]) / length  # Ω/km
    y0 = (row["G0"] + 1j * row["B0"]) / length * 1e-6  # µS/km -> S/km
    y1 = (row["G1"] + 1j * row["B1"]) / length * 1e-6  # µS/km -> S/km
    z_line, y_shunt = LineParameters._sym_to_zy_simple(n=len(phases), z0=z0, y0=y0, z1=z1, y1=y1)
    LineParameters._check_z_line_matrix(id=typ_id, z_line=z_line)

    lp = LineParameters(id=typ_id, z_line=z_line, y_shunt=y_shunt, line_type=line_type, sections=section)

    return lp


def elm_lne_to_lines(
    elm_lne: DGSTable,
    lines: dict[Id, Line],
    cubicle_buses: dict[str, Bus],
    line_params: dict[str, LineParameters],
    ground: Ground,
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

        ground:
            The ground object to connect to lines that have shunt components.
    """
    for row in elm_lne.values():
        line_id = row.id
        type_fid = row["typ_id"]  # FID of the line type
        bus1 = cubicle_buses[row["bus1"]]
        bus2 = cubicle_buses[row["bus2"]]
        length = row["dline"]
        phases = "abcn" if (bus1.phases == "abcn" and bus2.phases == "abcn") else "abc"

        if type_fid in line_params:
            lp = line_params[type_fid]
            if phases == "abcn" and lp._z_line.shape[0] == 3:
                phases = "abc"
        elif type_fid is None:  # Missing line type, generate a new one
            lp = typ_lne_from_elm_lne_to_lp(row=row, phases=phases, line_params=line_params)
        else:
            msg = f"typ_id {type_fid!r} of line {line_id!r} was not found in the 'type_lne' table"
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DGS_BAD_TYPE_ID)
        geometry = gps_coords_to_linestring(row)
        lines[line_id] = Line(
            id=line_id,
            bus1=bus1,
            bus2=bus2,
            length=length,
            parameters=lp,
            ground=ground if lp.with_shunt else None,
            phases=phases,
            max_loading=row.get("maxload", 100) / 100,
            geometry=geometry,
        )
