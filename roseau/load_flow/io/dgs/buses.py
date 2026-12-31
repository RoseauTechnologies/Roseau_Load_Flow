import logging

from roseau.load_flow.exceptions import RoseauLoadFlowException, RoseauLoadFlowExceptionCode
from roseau.load_flow.io.dgs.constants import BUS_PHASES
from roseau.load_flow.io.dgs.utils import DGSTable, gps_coords_to_point
from roseau.load_flow.models import Bus

logger = logging.getLogger(__name__)


#
# DGS -> RLF
#
def elm_term_to_buses(elm_term: DGSTable, buses: dict[str, Bus]) -> None:
    """Generate the buses of the network.

    Args:
        elm_term:
            The "ElmTerm" table containing the bus data.

        buses:
            The dictionary to store the buses into.
    """
    for fid, row in elm_term.items():
        name = row["loc_name"]
        bus_id = row.id
        ph_tech = row["phtech"]
        u_nom = row["uknom"] * 1e3  # phase-to-phase voltage (V)
        phases = BUS_PHASES.get(ph_tech)
        if phases is None:
            msg = f"The Ph tech {ph_tech!r} for bus with FID={fid!r} and loc_name={name!r} is not supported."
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DGS_BAD_PHASE_TECHNOLOGY)
        geometry = gps_coords_to_point(row)
        buses[fid] = Bus(
            id=bus_id,
            phases=phases,
            geometry=geometry,
            nominal_voltage=u_nom,
            min_voltage_level=row.get("vmin"),
            max_voltage_level=row.get("vmax"),
        )
