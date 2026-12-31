import cmath
import logging
import math

from roseau.load_flow.constants import SQRT3
from roseau.load_flow.io.dgs.utils import DGSTable
from roseau.load_flow.models import Bus, Ground, GroundConnection, VoltageSource
from roseau.load_flow.typing import Id

logger = logging.getLogger(__name__)


#
# DGS -> RLF
#
def elm_xnet_to_sources(
    elm_xnet: DGSTable,
    sources: dict[Id, VoltageSource],
    cubicle_buses: dict[str, Bus],
    ground: Ground,
    ground_connections: dict[Id, GroundConnection],
) -> set[Id]:
    """Generate the sources of the network from External Network data.

    The star point of an external grid is earthed (``cgnd = 0``, the default) or not
    (``cgnd = 1``), and connected to the neutral of its terminal (``iintgnd = 1``, the default) or
    not (``iintgnd = 0``). When the terminal has a neutral:

    - a star point connected to the neutral of the terminal earths this neutral, unless it is not
      earthed;
    - a star point not connected to the neutral of the terminal gives the source a floating
      neutral, itself earthed unless the star point is not earthed: the neutral of the terminal is
      then only earthed elsewhere, if at all.

    Args:
        elm_xnet:
            The "ElmXnet" table containing the external network data.

        sources:
            The dictionary to store the sources into.

        cubicle_buses:
            The dictionary of the buses indexed by the FID of their cubicles.

        ground:
            The ground of the network.

        ground_connections:
            The dictionary to store the ground connections of the earthed star points into.

    Returns:
        The IDs of the sources whose star point is not connected to the neutral of their bus: their
        buses must not be preferred as potential references.
    """
    separate_star_points: set[Id] = set()
    for row in elm_xnet.values():
        source_id = row.id
        bus = cubicle_buses[row["bus1"]]
        tap = row["usetp"]  # tap voltage (p.u.)
        un = bus._nominal_voltage
        assert un is not None, f"Bus {bus.id} of the source {source_id!r} has no nominal voltage"
        phi = math.radians(row.get("phiini", 0.0))  # angle (deg)
        voltage = cmath.rect(un / SQRT3 * tap, phi)  # phase-to-neutral voltage (V)
        earthed = row.get("cgnd") != 1
        star_point_connected = row.get("iintgnd") != 0

        # TODO remove hard coded phases (requires adapting voltages for delta sources)
        if "n" in bus.phases and not star_point_connected:
            # The star point is not connected to the neutral of the bus: the source has its own
            # neutral, earthed directly if the star point is earthed
            source = VoltageSource(id=source_id, bus=bus, phases="abcn", voltages=voltage, connect_neutral=False)
            if earthed:
                gc = GroundConnection(id=f"gc (source {source_id!r})", element=source, ground=ground)
                ground_connections[gc.id] = gc
            separate_star_points.add(source_id)
        else:
            source = VoltageSource(id=source_id, bus=bus, phases="abcn", voltages=voltage)
            if "n" in bus.phases and earthed:
                # The earthed star point is connected to the neutral of the bus
                gc = GroundConnection(id=f"gc (source {source_id!r})", element=bus, ground=ground)
                ground_connections[gc.id] = gc
        sources[source_id] = source
    return separate_star_points
