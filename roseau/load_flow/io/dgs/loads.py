import logging
import math
from typing import Literal, Protocol

from roseau.load_flow.exceptions import RoseauLoadFlowException, RoseauLoadFlowExceptionCode
from roseau.load_flow.io.dgs.constants import (
    GEN_STAT_PHASES,
    GENERAL_LOAD_INPUT_MODE,
    GENERAL_LOAD_PHASES,
    LOAD_I_SYM_FIELD_NAMES,
    LV_LOAD_PHASES,
    MV_LOAD_PHASES,
    PV_SYS_PHASES,
    PwFLoadType,
)
from roseau.load_flow.io.dgs.utils import DGSRow, DGSTable
from roseau.load_flow.models import Bus, Load, PowerLoad
from roseau.load_flow.typing import Id

logger = logging.getLogger(__name__)


def compute_q(s: float, p: float, pf_recap: Literal[0, 1]) -> float:
    """Compute the reactive power from apparent and active power and the power factor recap."""
    # TODO: verify in PwF that Q takes the sign of P (e.g. mode_inp="SP", S=5, P=-3, ind. -> Q=-4 or +4?)
    # P = S * PF
    # Q = sqrt(S^2 - P^2) * sgn(P) * (-1 if pf_recap=1 else 1 if pf_recap=0)
    q = math.copysign(math.sqrt(max(s**2 - p**2, 0.0)), p)  # S can be slightly below |P| due to rounding
    if pf_recap:
        return -q
    return q


def compute_mv_load_power(row: DGSRow, suffix: str) -> complex:
    """Compute the complex power of an MV Load.

    An MV load has load power (slini) and generation power (sgini). The powers are defined using
    `p*ini`, `s*ini` and `pf*_recap`.

    Args:
        row:
            The row of the load in the "ElmLodmv" table.

        suffix:
            The phase suffix. An empty string for balanced loads or one of "rst" for phases "abc" respectively.

    Returns:
        The total complex power of the MV load (load power - generation power) at the requested phase.
    """
    # Load power
    pl = row["plini" + suffix]
    sl = row["slini" + suffix]
    pf_recap = row["pf_recap" + suffix]
    ql = compute_q(s=sl, p=pl, pf_recap=pf_recap)
    scale_l = row["scale0"]
    power_l = (pl + 1j * ql) * scale_l
    # Generation power
    pg = row["pgini" + suffix]
    sg = row["sgini" + suffix]
    pfg_recap = row["pfg_recap" + suffix]
    qg = compute_q(s=sg, p=pg, pf_recap=pfg_recap)
    scale_g = row["gscale"]
    power_g = (pg + 1j * qg) * scale_g
    return power_l - power_g


def compute_lv_load_power(row: DGSRow, suffix: str) -> complex:
    """Compute the complex power of an LV Load.

    An LV load has load power (slini) only. The power is defined using `plini`, `slini` and `pf_recap`.

    Args:
        row:
            The row of the load in the "ElmLodLV" table.

        suffix:
            The phase suffix. An empty string for balanced loads or one of "rst" for phases "abc" respectively.

    Returns:
        The complex power of the LV load at the requested phase.
    """
    p = row["plini" + suffix]
    s = row["slini" + suffix]
    pf_recap = row["pf_recap" + suffix]
    scale = row["scale0"]
    q = compute_q(s=s, p=p, pf_recap=pf_recap)
    return (p + 1j * q) * scale


def compute_general_load_power(row: DGSRow, suffix: str) -> complex:
    """Compute the complex power of a General Load.

    A general load has load power (slini) only. The power is defined using one of (`plini`, `qlini`),
    (`plini`, `slini`, `pf_recap`), or (`qlini`, `slini`, `pf_recap`)

    Args:
        row:
            The row of the load in the "ElmLod" table.

        suffix:
            The phase suffix. An empty string for balanced loads or one of "rst" for phases "abc" respectively.

    Returns:
        The complex power of the general load at the requested phase.
    """
    input_mode = row["mode_inp"]
    values = [row[field + suffix] for field in GENERAL_LOAD_INPUT_MODE[input_mode]]
    if input_mode == "DEF":  # noqa: SIM114
        p, q = values
    elif input_mode == "PQ":
        p, q = values
    elif input_mode == "PC":
        p, pf, pf_recap = values
        q = 0 if pf == 0 else (p * math.tan(math.acos(pf)))
        q *= -1 if pf_recap else 1
    elif input_mode == "IC":
        # i, pf, pf_recap = values
        raise NotImplementedError(f"Input mode {input_mode!r} is not implemented yet.")
    elif input_mode == "SC":
        s, pf, pf_recap = values
        p = s * pf
        q = compute_q(s=s, p=p, pf_recap=pf_recap)
    elif input_mode == "QC":
        q, pf, pf_recap = values
        p = 0 if (pf == 1 or pf == -1) else (q / math.tan(math.acos(pf)))
        p *= -1 if pf_recap else 1
    elif input_mode == "IP":
        # i, p = values
        raise NotImplementedError(f"Input mode {input_mode!r} is not implemented yet.")
    elif input_mode == "SP":
        s, p, pf_recap = values
        q = compute_q(s=s, p=p, pf_recap=pf_recap)
    elif input_mode == "SQ":
        s, q, p_direc = values
        p = (-1 if p_direc else 1) * math.sqrt(max(s**2 - q**2, 0.0))
    else:
        raise AssertionError  # should never reach here
    scale = row["scale0"]
    return (p + 1j * q) * scale


def compute_pv_sys_power(row: DGSRow, suffix: str) -> complex:
    """Compute the complex power of a PV Sys.

    Args:
        row:
            The row of the load in the "ElmPvsys" table.

        suffix:
            The phase suffix. An empty string for balanced loads or one of "rst" for phases "abc" respectively.

    Returns:
        The complex power of the generator.
    """
    p = row["pgini" + suffix]
    q = row["qgini" + suffix]
    scale = row["scale0"]
    # I (Ali) commented the following two lines as "qgini" already includes the sign of q
    # pf_recap = row["pf_recap" + suffix]
    # q *= math.copysign(1, p) * (-1 if pf_recap else 1)
    return -(p + 1j * q) * scale


def compute_gen_stat_power(row: DGSRow, suffix: str) -> complex:
    """Compute the complex power of a Static Generator.

    Args:
        row:
            The row of the load in the "ElmGenStat" table.

        suffix:
            The phase suffix. An empty string for balanced loads or one of "rst" for phases "abc" respectively.

    Returns:
        The complex power of the generator.
    """
    p = row["pgini" + suffix]
    q = row["qgini" + suffix]
    scale = row["scale0"]
    # I (Ali) commented the following two lines as "qgini" already includes the sign of q
    # pf_recap = row["pf_recap" + suffix]
    # q *= math.copysign(1, p) * (-1 if pf_recap else 1)
    return -(p + 1j * q) * scale


class LoadPowerFunction(Protocol):
    def __call__(self, row: DGSRow, suffix: str) -> complex: ...


LOAD_POWER_FUNCTIONS: dict[PwFLoadType, LoadPowerFunction] = {
    "MV": compute_mv_load_power,
    "LV": compute_lv_load_power,
    "General": compute_general_load_power,
    "PV": compute_pv_sys_power,
    "GenStat": compute_gen_stat_power,
}


def compute_3phase_load_powers(
    row: DGSRow, i_sym: Literal[0, 1], factor: float, load_type: PwFLoadType
) -> tuple[complex, complex, complex]:
    """Compute the three-phase complex power of a load.

    The load can be balanced or unbalanced. The load can represent an "MV Load", an "LV Load", or a
    "General Load".

    Args:
        row:
            The row of the load in its table.

        i_sym:
            0 for balanced load, 1 for unbalanced load.

        factor:
            A factor to convert the power values from load type dependent PwF units to SI units.

        load_type:
            The type of the load: "MV", "LV", or "General".

    Returns:
        A 3-tuple of complex powers for each phase.
    """
    power_comp = LOAD_POWER_FUNCTIONS[load_type]
    if i_sym == 0:  # Balanced
        s_balanced = power_comp(row, suffix="")
        sa = s_balanced / 3
        sb = s_balanced / 3
        sc = s_balanced / 3
    elif i_sym == 1:  # Unbalanced
        sa = power_comp(row, suffix="r")
        sb = power_comp(row, suffix="s")
        sc = power_comp(row, suffix="t")
    else:
        raise NotImplementedError(i_sym)  # should never reach here
    return sa * factor, sb * factor, sc * factor


#
# DGS -> RLF
#
def elm_lod_all_to_loads(
    elm_lod: DGSTable,
    loads: dict[Id, Load],
    cubicle_buses: dict[str, Bus],
    factor: float,
    load_type: PwFLoadType,
) -> None:
    """Generate the loads of a given load type.

    Args:
        elm_lod:
            The table containing the load data.

        loads:
            The dictionary to store the loads into.

        cubicle_buses:
            The dictionary of the buses indexed by the FID of their cubicles.

        factor:
            The factor to multiply the load power (ex: 1e3 for kVA -> VA)

        load_type:
            The type of the PwF Load: "MV" (ElmLodmv), "LV" (ElmLodLV), "General" (ElmLod),
            "PV" (ElmPVSys), "GenStat" (ElmGenStat).
    """
    i_sym_field = LOAD_I_SYM_FIELD_NAMES[load_type]
    for row in elm_lod.values():
        load_id = row.id
        bus = cubicle_buses[row["bus1"]]
        phtech = row["phtech"]  # could be str (MV/General), int (LV), or None (missing)
        i_sym = row.get(i_sym_field) if i_sym_field is not None else None  # 0: Balanced, 1: Unbalanced

        if load_type == "MV":
            # Seems like MV Loads in PF just inherit the phase of the bus sometimes
            phases = MV_LOAD_PHASES.get(phtech) if phtech is not None else bus.phases
        elif load_type == "LV":
            phases = LV_LOAD_PHASES.get(phtech)
        elif load_type == "General":
            # Seems like General Loads in PF just inherit the phase of the bus sometimes
            phases = GENERAL_LOAD_PHASES.get(phtech) if phtech is not None else bus.phases
        elif load_type == "PV":
            phases = PV_SYS_PHASES.get(phtech)
            i_sym = 0  # Always balanced
            # TODO: Add control information (FlexibleParameters)
        elif load_type == "GenStat":
            phases = GEN_STAT_PHASES.get(phtech)
            i_sym = 0  # Always balanced
            # TODO: Add control information (FlexibleParameters)
        else:
            raise AssertionError(load_type)  # should never reach here

        if phases is None:
            msg = f"Ph tech {phtech!r} for {load_type} load {load_id!r} is not supported."
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DGS_BAD_PHASE_TECHNOLOGY)

        if i_sym == 0 or i_sym == 1:
            sa, sb, sc = compute_3phase_load_powers(row=row, i_sym=i_sym, factor=factor, load_type=load_type)
        else:
            # We don't know, try unbalanced first
            sa, sb, sc = compute_3phase_load_powers(row=row, i_sym=1, factor=factor, load_type=load_type)
            if sa == 0 and sb == 0 and sc == 0:
                # try balanced next
                sa, sb, sc = compute_3phase_load_powers(row=row, i_sym=0, factor=factor, load_type=load_type)

        # Balanced or Unbalanced
        loads[load_id] = PowerLoad(id=load_id, phases=phases, bus=bus, powers=[sa, sb, sc])
