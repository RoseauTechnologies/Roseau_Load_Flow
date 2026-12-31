import logging

from roseau.load_flow.exceptions import RoseauLoadFlowException, RoseauLoadFlowExceptionCode
from roseau.load_flow.io.dgs.utils import DGSTable, gps_coords_to_point
from roseau.load_flow.models import Bus, Switch
from roseau.load_flow.typing import Id

logger = logging.getLogger(__name__)


#
# DGS -> RLF
#
def elm_coup_to_switches(elm_coup: DGSTable, switches: dict[Id, Switch], cubicle_buses: dict[str, Bus]) -> None:
    """Generate the switches of the network.

    Args:
        elm_coup:
            The "ElmCoup" table containing the switch data.

        switches:
            The dictionary to store the switches into.

        cubicle_buses:
            The dictionary of the buses indexed by the FID of their cubicles.
    """
    for row in elm_coup.values():
        switch_id = row.id
        # TODO: use the detailed phase information instead of n
        nphase = row["nphase"]
        nneutral = row["nneutral"]
        if nphase != 3:
            msg = f"nphase={nphase!s} for switch {switch_id!r} is not supported. Only 3-phase switches are currently supported."
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DGS_BAD_PHASE_NUMBER)
        phases = "abcn" if nneutral else "abc"
        bus1 = cubicle_buses[row["bus1"]]
        bus2 = cubicle_buses[row["bus2"]]
        geometry = gps_coords_to_point(row)
        closed = bool(row["on_off"])
        switches[switch_id] = Switch(
            id=switch_id, phases=phases, bus1=bus1, bus2=bus2, closed=closed, geometry=geometry
        )
