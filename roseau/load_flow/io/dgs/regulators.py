import logging
from typing import TYPE_CHECKING, Final

import shapely

from roseau.load_flow.constants import SQRT3
from roseau.load_flow.exceptions import RoseauLoadFlowException, RoseauLoadFlowExceptionCode
from roseau.load_flow.io.dgs.utils import DGSRow, DGSTable, parse_extra_rlf_data
from roseau.load_flow.models import Bus, Ground, GroundConnection, RegulatorParameters, VoltageRegulator
from roseau.load_flow.models.regulator_parameters import PowerFactoryRegulatorConfiguration, PowerFactoryRegulatorType
from roseau.load_flow.typing import Id
from roseau.load_flow.utils import warn_external

if TYPE_CHECKING:
    import roseau.load_flow_single as rlfs

logger = logging.getLogger(__name__)

REGULATOR_CONFIGURATIONS: Final[dict[int, PowerFactoryRegulatorConfiguration]] = {
    1: "Star, 3-phase",
    2: "Star, 3 x 1-phase",
    3: "Closed delta, 3 x 1-phase",
    4: "Open delta, 2 x 1-phase",
}
"""The configurations of the PowerFactory step-voltage regulator types (``TypVoltreg.config``)."""
REGULATOR_TYPES: Final[dict[int, PowerFactoryRegulatorType]] = {0: "Type A", 1: "Type B"}
"""The types of the PowerFactory step-voltage regulators (``TypVoltreg.type``)."""


def _check_closed_delta_connection(row: DGSRow) -> None:
    """Check the connection of a closed-delta regulator type (``cldeltacn``): only the lagging one
    (0) is modelled, a leading one (1) is read as a lagging one with a warning."""
    type_id = row.id
    code = row.get("cldeltacn", 0)
    if code == 0:
        return
    if code == 1:
        warn_external(
            f"The step-voltage regulator type {type_id!r} is a leading closed delta, which is not "
            f"supported: it is read as a lagging closed delta."
        )
    else:
        msg = (
            f"The step-voltage regulator type {type_id!r} has an unknown closed delta connection "
            f"{code}: only the lagging (0) and leading (1) connections exist."
        )
        logger.error(msg)
        raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DGS_NOT_SUPPORTED)


#
# DGS -> RLF
#
def typ_voltreg_to_rp(
    typ_voltreg: DGSTable,
    regulator_params: dict[str, RegulatorParameters],
    multi_phase: bool = True,
) -> None:
    """Generate the regulator parameters from the "TypVoltreg" table.

    PowerFactory's step-voltage regulator type is read with
    :meth:`RegulatorParameters.from_power_factory`. The tap smoothing ``alpha`` has no PowerFactory
    equivalent: it is read from the description of the type (``desc:0``) when it holds
    roseau-load-flow data.

    Args:
        typ_voltreg:
            The "TypVoltreg" table containing the regulator types data.

        regulator_params:
            The dictionary to store the parameters into indexed by the type's FID.

        multi_phase:
            Whether the parameters are read for a multi-phase network or for its single-line
            equivalent.
    """
    supported = (1, 2, 3)
    for fid, row in typ_voltreg.items():
        type_id = row.id

        # Configuration (1: "Star, 3-phase" by default)
        config = row.get("config", 1)
        configuration = REGULATOR_CONFIGURATIONS.get(config)
        if configuration is None or config not in supported:
            msg = (
                f"The step-voltage regulator type {type_id!r} has the configuration {config}: only "
                f"the star and closed-delta configurations (1, 2, 3) are supported."
            )
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DGS_NOT_SUPPORTED)
        if configuration == "Closed delta, 3 x 1-phase":
            _check_closed_delta_connection(row)
        if multi_phase and configuration == "Star, 3-phase":
            warn_external(
                f"The step-voltage regulator type {type_id!r} is a 'Star, 3-phase' one, whose single "
                f"tap controller is read as three independent units."
            )

        # Type A or B
        kind_code = row.get("type", 0)
        kind = REGULATOR_TYPES.get(kind_code)
        if kind is None:
            warn_external(
                f"The step-voltage regulator type {type_id!r} has an unknown type {kind_code}, read "
                f"as a Type A regulator."
            )
            kind = "Type A"
        if row.get("itapzdep"):
            warn_external(
                f"The step-voltage regulator type {type_id!r} has a tap-dependent impedance, which "
                f"is not supported: its impedance at the neutral tap is used."
            )

        # Rated voltage (kV) and current (A). `In` first: PowerFactory's exports round the derived `Sb`
        un = row["Un"]
        sb_factor = SQRT3 if configuration == "Star, 3-phase" else 1.0
        in_ = row.get("In")
        if in_ is None:
            sb = row.get("Sb")
            if sb is None:
                msg = f"The step-voltage regulator type {type_id!r} has neither 'In' nor 'Sb'."
                logger.error(msg)
                raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DGS_MISSING_REQUIRED_DATA)
            in_ = sb / (sb_factor * un)  # kVA / kV = A

        # Regulation range (%)
        pc_reg = row.get("pcReg")
        if pc_reg is None:
            dutap, ntapmax = row.get("dutap"), row.get("ntapmax")
            if dutap is None or ntapmax is None:
                msg = f"The step-voltage regulator type {type_id!r} has neither 'pcReg' nor 'dutap' and 'ntapmax'."
                logger.error(msg)
                raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DGS_MISSING_REQUIRED_DATA)
            pc_reg = dutap * ntapmax

        # Series impedance. `uk`/`pcu` first: PowerFactory's exports round the derived `r1pu`/`x1pu`
        uk, pcu = row.get("uk"), row.get("pcu")
        if uk is None or pcu is None:
            r1pu, x1pu = row.get("r1pu"), row.get("x1pu")
            if r1pu is None or x1pu is None:
                msg = f"The step-voltage regulator type {type_id!r} has neither 'uk' and 'pcu' nor 'r1pu' and 'x1pu'."
                logger.error(msg)
                raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DGS_MISSING_REQUIRED_DATA)
            sb = sb_factor * un * 1e3 * in_  # VA
            uk = abs(complex(r1pu, x1pu)) * 100.0
            pcu = r1pu * sb

        rp = RegulatorParameters.from_power_factory(
            type_id,
            un=un,
            in_=in_,
            pc_reg=pc_reg,
            uk=uk,
            pcu=pcu,
            kind=kind,
            config=configuration,
        )

        # Extra data of roseau-load-flow (alpha)
        extra = parse_extra_rlf_data(row.get("desc:0"))
        if "alpha" in extra:
            rp = RegulatorParameters(
                type_id,
                sn=rp._sn,
                un=rp._un,
                z2=rp._z2,
                config=rp._config,
                u_range=rp._u_range,
                alpha=extra["alpha"],
            )
        regulator_params[fid] = rp


def check_elm_voltreg(row: DGSRow) -> None:
    """Check the control settings of a step-voltage regulator, warning about those that the
    continuous controller with independent units does not model.

    Raises:
        RoseauLoadFlowException: If the automatic tap changing is off (a fixed-tap regulator is
        not modelled).
    """
    idx = row.id
    if row.get("ntrcn") == 0:
        msg = f"The step-voltage regulator {idx!r} has no automatic tap changing, which is not supported."
        logger.error(msg)
        raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DGS_NOT_SUPPORTED)
    if row.get("i_cont") == 0:
        warn_external(f"The step-voltage regulator {idx!r} has a discrete tap changer, modelled as a continuous one.")
    if row.get("ildc"):
        warn_external(
            f"The step-voltage regulator {idx!r} has a line drop compensation, which is not supported: it is ignored."
        )
    if row.get("iRevPQ"):
        warn_external(
            f"The step-voltage regulator {idx!r} has a reverse power operation mode, which is "
            f"not supported: it is ignored."
        )


def regulator_geometry(row: DGSRow, bus1: "Bus | rlfs.Bus", bus2: "Bus | rlfs.Bus") -> shapely.Point | None:
    """The geometry of a step-voltage regulator: its GPS coordinates if any, else the middle of its
    buses (as for the transformers)."""
    lon, lat = row.get("GPSlon"), row.get("GPSlat")
    if lon is not None and lat is not None and (lon, lat) != (0, 0):
        return shapely.Point(lon, lat)
    elif bus1.geometry is not None and bus2.geometry is not None:
        return shapely.LineString([bus1.geometry, bus2.geometry]).centroid  # type: ignore
    else:
        return None


def elm_voltreg_to_regulators(
    elm_voltreg: DGSTable,
    regulators: dict[Id, VoltageRegulator],
    cubicle_buses: dict[str, Bus],
    regulator_params: dict[str, RegulatorParameters],
) -> list[VoltageRegulator]:
    """Generate the voltage regulators of the network.

    The configuration of the regulator type gives the shape of the regulator: the star
    configurations give a ``"wye"`` regulator with the phases ``"abcn"`` (the neutral carried
    through), which needs a neutral on both of its buses; the closed-delta configuration gives a
    closed-delta regulator with the phases ``"abc"``. Every unit regulates its own voltage at the
    setpoint ``usetp`` (p.u.).

    Args:
        elm_voltreg:
            The "ElmVoltreg" table containing the step-voltage regulators data.

        regulators:
            The dictionary to store the regulators into.

        cubicle_buses:
            The dictionary of the buses indexed by the FID of their cubicles.

        regulator_params:
            The dictionary of all regulator parameters indexed by their FID.

    Returns:
        The star regulators whose star point is earthed (``cgnd = 0``, the default): their
        source-side neutral must be connected to the ground.
    """
    earthed_star_points: list[VoltageRegulator] = []
    for row in elm_voltreg.values():
        idx = row.id
        check_elm_voltreg(row)
        if row.get("igang"):
            warn_external(
                f"The step-voltage regulator {idx!r} has ganged taps, which are not supported: its "
                f"units are controlled independently."
            )

        type_id = row["typ_id"]  # FID of the regulator type
        if type_id not in regulator_params:
            msg = f"The step-voltage regulator {idx!r} has an unknown type {type_id!r}."
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DGS_BAD_TYPE_ID)
        parameters = regulator_params[type_id]
        bus1 = cubicle_buses[row["buss"]]
        bus2 = cubicle_buses[row["busl"]]
        if parameters._config == "closed-delta":
            phases = "abc"
        else:
            if "n" not in bus1.phases or "n" not in bus2.phases:
                msg = (
                    f"The star step-voltage regulator {idx!r} is connected to a terminal without "
                    f"neutral, which is not supported: a star regulator needs a neutral (ABC-N "
                    f"terminals) on both sides."
                )
                logger.error(msg)
                raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DGS_BAD_PHASE_TECHNOLOGY)
            phases = "abcn"
        u_ref = row.get("usetp")
        geometry = regulator_geometry(row, bus1=bus1, bus2=bus2)
        regulator = VoltageRegulator(
            id=idx,
            bus1=bus1,
            bus2=bus2,
            parameters=parameters,
            u_ref=1.0 if u_ref is None else u_ref,
            phases=phases,
            max_loading=row.get("maxload", 100) / 100,
            geometry=geometry,
        )
        regulators[idx] = regulator
        if parameters._config == "wye" and row.get("cgnd") != 1:
            earthed_star_points.append(regulator)
    return earthed_star_points


def voltreg_to_regulators(
    typ_voltreg: DGSTable,
    elm_voltreg: DGSTable,
    regulators: dict[Id, VoltageRegulator],
    cubicle_buses: dict[str, Bus],
) -> list[VoltageRegulator]:
    """Generate the regulator parameters and the voltage regulators of the network.

    Args:
        typ_voltreg:
            The "TypVoltreg" table containing the regulator types data.

        elm_voltreg:
            The "ElmVoltreg" table containing the step-voltage regulators data.

        regulators:
            The dictionary to store the regulators into.

        cubicle_buses:
            The dictionary of the buses indexed by the FID of their cubicles.

    Returns:
        The star regulators whose star point is earthed (see :func:`earth_star_points`).
    """
    if not elm_voltreg:
        return []
    regulator_params: dict[str, RegulatorParameters] = {}  # key is the FID
    typ_voltreg_to_rp(typ_voltreg=typ_voltreg, regulator_params=regulator_params)
    return elm_voltreg_to_regulators(
        elm_voltreg=elm_voltreg,
        regulators=regulators,
        cubicle_buses=cubicle_buses,
        regulator_params=regulator_params,
    )


def earth_star_points(
    regulators: list[VoltageRegulator], ground: Ground, ground_connections: dict[Id, GroundConnection]
) -> None:
    """Earth the source-side neutral of the star regulators whose star point is earthed, unless it
    already is.

    This must be done once the potential references of the network are added: as in PowerFactory,
    the star point is earthed in addition to the other earthings of the network.
    """
    for regulator in regulators:
        bus = regulator.bus1
        if not any(
            isinstance(e, GroundConnection) and e.element is bus and e.phase == "n" for e in bus._connected_elements
        ):
            gc = GroundConnection(id=f"gc (regulator {regulator.id!r})", element=bus, ground=ground)
            ground_connections[gc.id] = gc
