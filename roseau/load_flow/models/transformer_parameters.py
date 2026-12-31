import cmath
import logging
import math
import re
from functools import lru_cache
from importlib import resources
from pathlib import Path
from typing import Final, Literal, NoReturn, Self

import numpy as np
import pandas as pd

from roseau.load_flow.constants import SQRT3
from roseau.load_flow.exceptions import RoseauLoadFlowException, RoseauLoadFlowExceptionCode
from roseau.load_flow.types import TransformerCooling, TransformerCore, TransformerInsulation
from roseau.load_flow.typing import Complex, Float, Id, JsonDict, QtyOrMag
from roseau.load_flow.units import Q_, ureg_wraps
from roseau.load_flow.utils import CatalogueMixin, Identifiable, JsonMixin, pretty_unit, warn_external
from roseau.load_flow_engine.cy_engine import (
    CyCenterTransformer,
    CySingleTransformer,
    CyThreePhaseTransformer,
    CyTransformer,
)

logger = logging.getLogger(__name__)

# Zero-sequence magnetizing impedance of three-limb cores (p.u.), IEC 60076-8 Table 1
_THREE_LIMB_ZM0 = 0.5
# Zero-sequence resistance and reactance of zigzag LV windings over those of `z2`. Only the LV
# windings carry the current: they have about half of the copper losses, and the leakage is the one
# between the two halves of each winding
_ZIGZAG_R20 = 0.5
_ZIGZAG_X20 = 0.15  # Cahier technique Schneider Electric no. 18, Fig. 23: 0.1 to 0.2
# PowerFactory's ratio of the magnetizing impedance to uk0 for transformers without zero-sequence magnetizing current
_PWF_ZX0_OPEN = 1e6
# Reluctance of the return path over that of a wound limb, for a yoke span of 0.8 times the limb height
_RETURN_LIMBS_RELUCTANCE = {
    TransformerCore.FOUR_LIMB: 2 * 0.8 + 1,  # one return limb, same cross-section as the wound limbs
    TransformerCore.FIVE_LIMB: (2 * 0.8 / 0.7 + 1 / 0.57) / 2,  # two in parallel, sections of 0.7 (yokes) and 0.57
}


class TransformerParameters(Identifiable, JsonMixin, CatalogueMixin[pd.DataFrame]):
    """Parameters that define electrical models of transformers."""

    is_multi_phase: Final = True

    # Power Transformers General specification can be found in IEC 60076-1

    # fmt: off
    allowed_vector_groups: Final = {
        # Common connections (clock numbers 0, 1, 5, 6, 11)
        "Dd0", "Yy0", "YNy0", "Yyn0", "YNyn0", "Dz0", "Dzn0",
        "Dy1", "Dyn1", "Yz1", "YNz1", "Yzn1", "YNzn1", "Yd1", "YNd1",
        "Dy5", "Dyn5", "Yz5", "YNz5", "Yzn5", "YNzn5", "Yd5", "YNd5",
        "Dd6", "Yy6", "YNy6", "Yyn6", "YNyn6", "Dz6", "Dzn6",
        "Dy11", "Dyn11", "Yz11", "YNz11", "Yzn11", "YNzn11", "Yd11", "YNd11",
        # Additional connections (clock numbers 2, 4, 7, 8, 10)
        "Dd2", "Dz2", "Dzn2",
        "Dd4", "Dz4", "Dzn4",
        "Dy7", "Dyn7", "Yz7", "YNz7", "Yzn7", "YNzn7", "Yd7", "YNd7",
        "Dd8", "Dz8", "Dzn8",
        "Dd10", "Dz10", "Dzn10",
        # Untrue connections (Yy with clock numbers 2, 4, 8, 10)
        "Yy2", "YNy2", "Yyn2", "YNyn2",
        "Yy4", "YNy4", "Yyn4", "YNyn4",
        "Yy8", "YNy8", "Yyn8", "YNyn8",
        "Yy10", "YNy10", "Yyn10", "YNyn10",
        # Single-phase transformers
        "Ii0", "Iii0",
        "Ii6", "Iii6",
    }
    """Allowed vector groups for transformers."""
    # fmt: on

    @ureg_wraps(
        None, (None, None, None, "V", "V", "VA", "ohm", "S", "Hz", "ohm", "S", None, None, None, None, None, None)
    )
    def __init__(
        self,
        id: Id,
        *,
        vg: str,
        uhv: QtyOrMag[Float],
        ulv: QtyOrMag[Float],
        sn: QtyOrMag[Float],
        z2: QtyOrMag[Complex],
        ym: QtyOrMag[Complex],
        fn: QtyOrMag[Float] | None = None,
        z20: QtyOrMag[Complex] | None = None,
        ym0: QtyOrMag[Complex] | None = None,
        core: str | TransformerCore | None = None,
        manufacturer: str | None = None,
        range: str | None = None,
        efficiency: str | None = None,
        cooling: str | TransformerCooling | None = None,
        insulation: str | TransformerInsulation | None = None,
    ) -> None:
        """TransformerParameters constructor.

        Args:
            id:
                A unique ID of the transformer parameters, typically its canonical name.

            vg:
                The vector group of the transformer.

                For three-phase transformers, ``Dyn11`` denotes a delta-wye connection with -30° phase
                displacement. Allowed windings are ``D`` for delta, ``Y`` for wye, ``Z`` for zigzag.

                For single-phase transformers, ``Ii0`` denotes a normal in-phase connection and
                ``Ii6`` denotes an inverted connection.

                For center-tapped transformers, ``Iii0`` denotes a normal in-phase connection and
                ``Iii6`` denotes an inverted connection.

            uhv:
                Rated phase-to-phase voltage of the HV side (V)

            ulv:
                Rated no-load phase-to-phase voltage of the LV side (V)

            sn:
                The nominal power of the transformer (VA)

            z2:
                The series impedance located at the LV side of the transformer.

            ym:
                The magnetizing admittance located at the HV side of the transformer.

            fn:
                The nominal frequency of the transformer (Hz). Default is None. The frequency is not
                currently used in the transformer model as the transformer parameters already in Ohm
                and Siemens. It is only used when converting the transformer parameters to other
                formats, like PowerFactory.

            z20:
                The zero-sequence series impedance located at the LV side of the transformer. By
                default, it is equal to ``z2``, except for zigzag LV windings where it is estimated
                as ``0.5 * r2 + 0.15j * x2``. Only for three-phase transformers.

            ym0:
                The zero-sequence magnetizing admittance located at the HV side of the transformer,
                per winding like ``ym``. By default, it is estimated from ``core``. Only for
                three-phase transformers.

            core:
                The magnetic core of the transformer: ``"bank"`` (three single-phase units),
                ``"three-limb"`` (default), ``"four-limb"`` or ``"five-limb"``. It is only used to
                estimate ``ym0`` and has no effect when ``ym0`` is provided. Only for three-phase
                transformers.

            manufacturer:
                The name of the manufacturer for the transformer. Informative only, it has no impact
                on the load flow. It is filled automatically when the parameters when imported from
                the catalogue.

            range:
                The product range for the transformer as defined by the manufacturer. Informative
                only, it has no impact on the load flow. It is filled automatically when the
                parameters when imported from the catalogue.

            efficiency:
                The efficiency class of the transformer. Informative only, it has no impact on the
                load flow. It is filled automatically when the parameters when imported from the
                catalogue. The efficiency class used in the catalogue follows the `Eco-Design`
                requirements as defined by the `EN 50629` standard.

            cooling:
                The cooling class of the transformer according to IEC 60076 (ONAN, ONAF, etc.).
                Informative only, it has no impact on the load flow. The cooling class is defined by
                IEC 60076 parts 2, 11 and 15.

            insulation:
                The transformer insulation technology (dry-type, liquid-immersed, gas-filled).
                Informative only, it has no impact on the load flow.
        """
        super().__init__(id)
        sn = float(sn)
        uhv = float(uhv)
        ulv = float(ulv)
        if fn is not None:
            fn = float(fn)
        z2 = complex(z2)
        ym = complex(ym)
        core = TransformerCore(core) if core else None

        # Check
        if uhv < ulv:
            msg = (
                f"Transformer parameters {id!r} has the low voltage higher than the high voltage: "
                f"uhv={uhv} V and ulv={ulv} V."
            )
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.BAD_TRANSFORMER_VOLTAGES)
        if cmath.isclose(z2, 0, abs_tol=1e-8):
            msg = (
                f"Transformer parameters {id!r} has a null series impedance z2. Ideal transformers "
                f"are not supported yet."
            )
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.BAD_TRANSFORMER_IMPEDANCE)

        # Extract the windings of the HV and LV sides of the transformer
        whv, wlv, clock = self.extract_windings(vg=vg)

        self._vg: str = f"{whv}{wlv}{clock}"  # normalized vector group

        # Zero-sequence parameters
        if (z20 is not None or ym0 is not None or core is not None) and self.type != "three-phase":
            msg = (
                f"Transformer parameters {id!r} with vector group {self._vg!r} cannot have zero-sequence "
                f"parameters or a magnetic core type: z20, ym0 and core are only for three-phase transformers."
            )
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.BAD_TRANSFORMER_PARAMETERS)
        z20 = self._estimate_z20(wlv=wlv, z2=z2) if z20 is None else complex(z20)
        if cmath.isclose(z20, 0, abs_tol=1e-8):
            msg = f"Transformer parameters {id!r} has a null zero-sequence series impedance z20."
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.BAD_TRANSFORMER_IMPEDANCE)
        if core is None and self.type == "three-phase":
            core = TransformerCore.THREE_LIMB
        ym0 = self._estimate_ym0(core=core, whv=whv, uhv=uhv, sn=sn, ym=ym) if ym0 is None else complex(ym0)
        self._sn: float = sn
        self._uhv: float = uhv
        self._ulv: float = ulv
        self._fn: float | None = fn
        self._z2: complex = z2
        self._ym: complex = ym
        self._z20: complex = z20
        self._ym0: complex = ym0
        self._core: TransformerCore | None = core
        self._manufacturer: str | None = manufacturer
        self._range: str | None = range
        self._efficiency: str | None = efficiency
        self._cooling = TransformerCooling(cooling) if cooling else None
        self._insulation = TransformerInsulation(insulation) if insulation else None

        # Change the voltages if the reference voltages is phase-to-neutral
        if whv[0] == "Y":
            uhv /= SQRT3
        elif whv[0] == "Z":
            uhv /= 3.0
        if wlv[0] == "y":
            ulv /= SQRT3
        elif wlv[0] == "z":
            ulv /= 3.0

        n_of_winding = {"y": 4, "z": 4, "yn": 4, "zn": 4, "d": 3, "i": 2, "ii": 3}
        n1 = n_of_winding[whv.lower()]
        n2 = n_of_winding[wlv.lower()]

        self._k: float = ulv / uhv
        self._n1: int = n1
        self._n2: int = n2
        self._whv: str = whv
        self._wlv: str = wlv
        self._clock: int = clock

        self._elements = set()  # Set of elements using this transformer parameters object

        # Filled using alternative constructor `from_open_and_short_circuit_tests`
        self._p0: float | None = None
        self._i0: float | None = None
        self._psc: float | None = None
        self._vsc: float | None = None
        self._has_test_results: bool = False

    def __repr__(self) -> str:
        s = f"<{type(self).__name__}: id={self.id!r}, vg={self._vg!r}, sn={self._sn}, uhv={self._uhv}, ulv={self._ulv}"
        for attr, val in (
            ("fn", self._fn),
            ("p0", self._p0),
            ("i0", self._i0),
            ("psc", self._psc),
            ("vsc", self._vsc),
            ("core", self._core),
            ("manufacturer", self._manufacturer),
            ("range", self._range),
            ("efficiency", self._efficiency),
            ("cooling", self._cooling),
            ("insulation", self._insulation),
        ):
            if val is not None:
                if isinstance(val, str):
                    val = str(val)  # normalize enumerations
                s += f", {attr}={val!r}"
        s += ">"
        return s

    @property
    def type(self) -> Literal["three-phase", "single-phase", "center-tapped"]:
        """The type of transformer parameters.

        It can be ``three-phase``, ``single-phase`` or ``center-tapped``.
        """
        if self._vg in ("Ii0", "Ii6"):
            return "single-phase"
        elif self._vg in ("Iii0", "Iii6"):
            return "center-tapped"
        else:
            return "three-phase"

    @property
    def vg(self) -> str:
        """The vector group of the transformer.

        For three-phase transformers, ``Dyn11`` denotes a delta-wye connection with -30° phase
        displacement. Allowed windings are ``D`` for delta, ``Y`` for wye, ``Z`` for zigzag.

        For single-phase transformers, ``Ii0`` denotes a normal in-phase connection and ``Ii6``
        denotes an inverted connection.

        For center-tapped transformers, ``Iii0`` denotes a normal in-phase connection and ``Iii6``
        denotes an inverted connection.
        """
        return self._vg

    @property
    def whv(self) -> str:
        """The HV winding of the transformer.

        The following values are used:
        - ``D``: a Delta connection
        - ``Y`` or ``Yn``: a Wye connection
        - ``Z`` or ``Zn``: a Zigzag connection
        - ``I``: single-phase
        """
        return self._whv

    @property
    def wlv(self) -> str:
        """The LV winding of the transformer.

        The following values are used:
        - ``d``: a Delta connection
        - ``y`` or ``yn``: a Wye connection
        - ``z`` or ``zn``: a Zigzag connection
        - ``i``: single-phase
        - ``ii`` split-phase (i.e center-tapped)
        """
        return self._wlv

    @property
    def clock(self) -> int:
        """The clock number (phase displacement) as indicated by the vector group."""
        return self._clock

    # Keep old properties for backward compatibility
    winding1 = whv
    winding2 = wlv
    phase_displacement = clock

    @property
    def uhv(self) -> Q_[float]:
        """Rated phase-to-phase voltage of the HV side (V)."""
        return Q_(self._uhv, "V")

    @property
    def ulv(self) -> Q_[float]:
        """Rated no-load phase-to-phase voltage of the LV side (V)."""
        return Q_(self._ulv, "V")

    @property
    def sn(self) -> Q_[float]:
        """The nominal power of the transformer (VA)."""
        return Q_(self._sn, "VA")

    @property
    def fn(self) -> Q_[float] | None:
        """The nominal frequency of the transformer (Hz)."""
        return Q_(self._fn, "Hz") if self._fn is not None else None

    @property
    def z2(self) -> Q_[complex]:
        """The series impedance of the transformer (Ohm)."""
        return Q_(self._z2, "ohm")

    @property
    def ym(self) -> Q_[complex]:
        """The magnetizing admittance of the transformer (S)."""
        return Q_(self._ym, "S")

    @property
    def z20(self) -> Q_[complex]:
        """The zero-sequence series impedance of the transformer (Ohm)."""
        return Q_(self._z20, "ohm")

    @property
    def ym0(self) -> Q_[complex]:
        """The zero-sequence magnetizing admittance of the transformer (S)."""
        return Q_(self._ym0, "S")

    @property
    def core(self) -> TransformerCore | None:
        """The magnetic core of the transformer (three single-phase units, three-limb, ...).

        It is None for single-phase and center-tapped transformers.
        """
        return self._core

    @property
    def k(self) -> Q_[float]:
        """The transformation ratio of the transformer."""
        return Q_(self._k, "")

    @property
    def orientation(self) -> float:
        """The orientation of the transformer: 1 for direct windings or -1 for reverse windings."""
        return -1.0 if 3 < self._clock < 9 else 1.0

    @property
    def p0(self) -> Q_[float]:
        """Losses during open-circuit test (W)."""
        if self._p0 is None:
            assert not self._has_test_results, "Missing p0 from open-circuit test results."
            self._p0, self._i0 = self._compute_open_circuit_parameters()
        return Q_(self._p0, "W")

    @property
    def i0(self) -> Q_[float]:
        """Current during open-circuit test (%)."""
        if self._i0 is None:
            assert not self._has_test_results, "Missing i0 from open-circuit test results."
            self._p0, self._i0 = self._compute_open_circuit_parameters()
        return Q_(self._i0, "")

    @property
    def psc(self) -> Q_[float]:
        """Losses during short-circuit test (W)."""
        if self._psc is None:
            assert not self._has_test_results, "Missing psc from short-circuit test results."
            self._psc, self._vsc = self._compute_short_circuit_parameters()
        return Q_(self._psc, "W")

    @property
    def vsc(self) -> Q_[float]:
        """Voltages on LV side during short-circuit test (%)."""
        if self._vsc is None:
            assert not self._has_test_results, "Missing vsc from short-circuit test results."
            self._psc, self._vsc = self._compute_short_circuit_parameters()
        return Q_(self._vsc, "")

    @property
    def manufacturer(self) -> str | None:
        """The name of the manufacturer for the transformer.

        Informative only, it has no impact on the load flow. It is filled automatically when the
        parameters are imported from the catalogue.
        """
        return self._manufacturer

    @property
    def range(self) -> str | None:
        """The product range for the transformer as defined by the manufacturer.

        Informative only, it has no impact on the load flow. It is filled automatically when the
        parameters are imported from the catalogue.
        """
        return self._range

    @property
    def efficiency(self) -> str | None:
        """The efficiency class of the transformer.

        Informative only, it has no impact on the load flow. It is filled automatically when the
        parameters imported from the catalogue. The efficiency class used in the catalogue follows
        the `Eco-Design` requirements as defined by the `EN 50629` standard.
        """
        return self._efficiency

    @property
    def cooling(self) -> TransformerCooling | None:
        """The cooling class of the transformer according to IEC 60076 (ONAN, ONAF, AN, ...)."""
        return self._cooling

    @property
    def insulation(self) -> TransformerInsulation | None:
        """The insulation technology of the transformer (dry-type, liquid-immersed, gas-filled)."""
        return self._insulation

    def _rating_pretty(self) -> str:
        """Return a pretty string representation of the transformer rating."""
        return f"{pretty_unit(self._sn, 'VA')} - {pretty_unit(self._uhv, 'V')} / {pretty_unit(self._ulv, 'V')}"

    @staticmethod
    def _estimate_z20(wlv: str, z2: complex) -> complex:
        """Estimate the zero-sequence series impedance from the LV winding, whatever the magnetic core."""
        if wlv[0] == "z":
            return complex(_ZIGZAG_R20 * z2.real, _ZIGZAG_X20 * z2.imag)
        return z2

    @staticmethod
    def _estimate_ym0(core: TransformerCore | None, whv: str, uhv: float, sn: float, ym: complex) -> complex:
        """Estimate the zero-sequence magnetizing admittance of the HV windings from the type of the core."""
        if core is None or core == TransformerCore.BANK:
            return ym
        elif core == TransformerCore.THREE_LIMB:
            # The flux returns outside the core: linear and independent of the magnetizing current
            zb = uhv**2 / sn
            if whv[0] == "D":
                zb *= 3
            return 1 / (1j * _THREE_LIMB_ZM0 * zb)
        else:
            # The return path carries the flux of the three wound limbs
            return ym * (1 + 3 * _RETURN_LIMBS_RELUCTANCE[core])

    @classmethod
    def _compute_zy(
        cls, vg: str, uhv: Float, ulv: Float, sn: Float, p0: Float, i0: Float, psc: Float, vsc: Float
    ) -> tuple[Complex, Complex]:
        whv, wlv, _ = cls.extract_windings(vg=vg)

        # Open-circuit (no-load) test
        # ---------------------------
        # Iron losses resistance (Ohm)
        if p0 > 0:
            r_iron = uhv**2 / p0
            y_iron = 1 / r_iron
        else:  # no iron losses
            y_iron = 0
        # Magnetizing inductance (Henry) * omega (rad/s)
        s0 = i0 * sn
        if s0 > p0:
            lm_omega = uhv**2 / np.sqrt(s0**2 - p0**2)
            y_lm = 1 / (1j * lm_omega)
        else:  # no magnetizing reactance
            y_lm = 0j
        ym = y_iron + y_lm
        if whv[0] == "D":
            ym /= 3

        # Short-circuit test
        # ------------------
        # Copper losses resistance (Ohm)
        r2 = psc * (ulv / sn) ** 2
        z2_mag = vsc * ulv**2 / sn
        # Leakage inductance (Henry) * omega (rad/s)
        if z2_mag > r2:  # noqa: SIM108
            l2_omega = np.sqrt(z2_mag**2 - r2**2)
        else:  # no leakage reactance
            l2_omega = 0.0
        z2 = r2 + 1j * l2_omega
        if wlv[0] == "d":
            z2 *= 3

        return z2, ym

    @classmethod
    def _compute_pwf_zero_sequence(
        cls,
        vg: str,
        uhv: Float,
        ulv: Float,
        sn: Float,
        p0: Float,
        i0: Float,
        uk0: Float,
        ur0: Float,
        zx0: Float,
        rtox0: Float,
        ignore_delta_zx0: bool = True,
    ) -> tuple[Complex | None, Complex | None]:
        """Compute z20 and ym0 from PowerFactory's data, or None for the values that are not defined.

        PowerFactory hides and neglects the magnetizing impedance when a delta winding short-circuits
        it. Its value is only meaningful (``ignore_delta_zx0=False``) in the files exported by RLFS.
        """
        if not uk0:
            return None, None
        whv, wlv, _ = cls.extract_windings(vg=vg)

        z20 = (ur0 + 1j * math.sqrt(max(uk0**2 - ur0**2, 0.0))) * ulv**2 / sn
        if wlv[0] == "d":
            z20 *= 3

        if ignore_delta_zx0 and (whv[0] == "D" or wlv[0] == "d"):
            _, ym = cls._compute_zy(vg=vg, uhv=uhv, ulv=ulv, sn=sn, p0=p0, i0=i0, psc=0.0, vsc=0.0)
            return z20, ym
        if not zx0:
            return z20, None
        zm0 = zx0 * uk0 * (rtox0 + 1j) / np.hypot(rtox0, 1) * uhv**2 / sn
        if whv[0] == "D":
            zm0 *= 3
        return z20, 1 / zm0

    def _to_pwf_zero_sequence(self) -> tuple[float, float, float, float]:
        """Compute PowerFactory's uk0, ur0 (p.u.), zx0 and rtox0, the inverse of `_compute_pwf_zero_sequence`."""
        zb_hv = self._uhv**2 / self._sn * (3 if self._whv[0] == "D" else 1)
        zb_lv = self._ulv**2 / self._sn * (3 if self._wlv[0] == "d" else 1)
        uk0 = abs(self._z20) / zb_lv
        ur0 = self._z20.real / zb_lv
        ym0_mag = abs(self._ym0)
        if ym0_mag == 0:
            return uk0, ur0, _PWF_ZX0_OPEN, 0.0
        zx0 = 1 / (ym0_mag * zb_hv * uk0)
        rtox0 = self._ym0.real / max(-self._ym0.imag, 1e-6 * ym0_mag)  # finite without a reactive part
        return uk0, ur0, zx0, rtox0

    @classmethod
    @ureg_wraps(
        None,
        (
            None,
            None,
            None,
            "MVA",
            "kV",
            "kV",
            None,
            None,
            None,
            "percent",
            "kW",
            "percent",
            "kW",
            "percent",
            "percent",
            None,
            None,
            None,
            None,
            None,
            None,
            None,
        ),
    )
    def from_power_factory(
        cls,
        id: Id,
        *,
        tech: Literal[2, "single-phase", 3, "three-phase"],
        sn: QtyOrMag[Float],
        uhv: QtyOrMag[Float],
        ulv: QtyOrMag[Float],
        vg_hv: str,
        vg_lv: str,
        phase_shift: int,
        uk: QtyOrMag[Float],
        pc: QtyOrMag[Float],
        curmg: QtyOrMag[Float],
        pfe: QtyOrMag[Float],
        uk0: QtyOrMag[Float] = 0.0,
        ur0: QtyOrMag[Float] = 0.0,
        zx0: Float = 0.0,
        rtox0: Float = 0.0,
        # Roseau parameters
        manufacturer: str | None = None,
        range: str | None = None,
        efficiency: str | None = None,
        cooling: str | TransformerCooling | None = None,
        insulation: str | TransformerInsulation | None = None,
    ) -> Self:
        """Create a transformer parameters object from PowerFactory "TypTr2" data.

        Note that only two-winding three-phase transformers are currently supported.

        Args:
            id:
                A unique ID of the transformer parameters.

            tech:
                PwF parameter `nt2ph` (Technology). The technology of the transformer; either
                `'single-phase'` or `2` for single-phase transformers or `'three-phase'` or `3` for
                three-phase transformers.

            sn:
                PwF parameter `strn` (Rated Power). The rated power of the transformer in (MVA).

            uhv:
                PwF parameter `utrn_h` (Rated Voltage HV-Side). The rated phase-to-phase voltage of
                the transformer on the HV side.

            ulv:
                PwF parameter `utrn_l` (Rated Voltage LV-Side). The rated phase-to-phase voltage of
                the transformer on the LV side.

            vg_hv:
                PwF parameter `tr2cn_h` (Vector Group HV-Side). The vector group of the high voltage
                side. It can be one of `'D'`, `'Y'`, `'Yn'`, `'Z'`, `'Zn'`.

            vg_lv:
                PwF parameter `tr2cn_l` (Vector Group LV-Side). The vector group of the low voltage
                side. It can be one of `'d'`, `'y'`, `'yn'`, `'z'`, `'zn'`.

            phase_shift:
                PwF parameter `nt2ag` (Vector Group Phase Shift). The phase shift of the vector
                group in (degrees).

            uk:
                PwF parameter `uktr` (Positive Sequence Impedance Short-Circuit Voltage). The
                positive sequence impedance i.e the voltage in (%) obtained from the short-circuit
                test.

            pc:
                PwF parameter `pcutr` (Positive Sequence Impedance Copper Losses). The positive
                sequence impedance copper losses i.e the power in (kW) obtained from the short
                circuit test.

            curmg:
                PwF parameter `curmg` (Magnetizing Impedance - No Load Current). The magnetizing
                current i.e. the current in (%) obtained from the no-load (open-circuit) test.

            pfe:
                PwF parameter `pfe` (Magnetizing Impedance - No Load Losses). The magnetizing
                impedance i.e. the power losses in (kW) obtained from the no-load test.

            uk0:
                PwF parameter `uk0tr` (Zero Sequence Impedance Short-Circuit Voltage). The
                zero-sequence short-circuit voltage in (%). By default, or if it is zero, the
                zero-sequence parameters take the default values of `TransformerParameters` and
                `ur0`, `zx0` and `rtox0` are ignored. Only for three-phase transformers.

            ur0:
                PwF parameter `ur0tr` (Zero Sequence Impedance SHC-Voltage). The real part of the
                zero-sequence short-circuit voltage in (%).

            zx0:
                PwF parameter `zx0hl_n` (Zero Sequence Magnetizing Impedance / uk0). The ratio of
                the zero-sequence magnetizing impedance to `uk0`. By default, or if it is zero, the
                zero-sequence magnetizing admittance takes the default value of
                `TransformerParameters`. It is ignored for transformers with a delta winding, like
                in PowerFactory, and the positive-sequence magnetizing admittance is used.

            rtox0:
                PwF parameter `rtox0_n` (Zero Sequence Magnetizing R/X ratio). The R/X ratio of the
                zero-sequence magnetizing impedance.

            manufacturer:
                The name of the manufacturer for the transformer. Informative only, it has no impact
                on the load flow.

            range:
                The name of the product range for the transformer. Informative only, it has no impact
                on the load flow.

            efficiency:
                The efficiency class of the transformer. Informative only, it has no impact on the
                load flow.

            cooling:
                The cooling class of the transformer according to IEC 60076 (ONAN, ONAF, etc.).
                Informative only, it has no impact on the load flow. The cooling class is defined by
                IEC 60076 parts 2, 11 and 15.

            insulation:
                The transformer insulation technology (dry-type, liquid-immersed, gas-filled).
                Informative only, it has no impact on the load flow.

        Returns:
            The corresponding transformer parameters object.
        """
        # Type: from vector group data and technology
        tech_norm = str(tech).upper().replace(" ", "-")
        if tech_norm.startswith("SINGLE-PHASE") or tech_norm == "2":
            vg = "Ii0"  # TODO do we have vector group data for single-phase transformers?
        elif tech_norm.startswith("THREE-PHASE") or tech_norm == "3":
            vg = f"{vg_hv.upper()}{vg_lv.lower()}{phase_shift}"
        else:
            msg = f"Expected tech='single-phase' or 'three-phase', got {tech!r} for transformer parameters {id!r}."
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.BAD_TRANSFORMER_TYPE)

        z20, ym0 = cls._compute_pwf_zero_sequence(
            vg=vg,
            uhv=uhv * 1e3,
            ulv=ulv * 1e3,
            sn=sn * 1e6,
            p0=pfe * 1e3,
            i0=curmg / 100,
            uk0=uk0 / 100,
            ur0=ur0 / 100,
            zx0=zx0,
            rtox0=rtox0,
        )
        return cls.from_open_and_short_circuit_tests(
            id=id,
            vg=vg,
            uhv=uhv * 1e3,
            ulv=ulv * 1e3,
            sn=sn * 1e6,
            p0=pfe * 1e3,
            i0=curmg / 100,
            psc=pc * 1e3,
            vsc=uk / 100,
            z20=z20,
            ym0=ym0,
            manufacturer=manufacturer,
            range=range,
            efficiency=efficiency,
            cooling=cooling,
            insulation=insulation,
        )

    @classmethod
    @ureg_wraps(
        None,
        (
            None,
            None,
            None,
            "kV",
            "kVA",
            None,
            "percent",
            "percent",
            "percent",
            "percent",
            "percent",
            None,
            None,
            None,
            None,
            None,
            None,
            None,
        ),
    )
    def from_open_dss(  # noqa: C901
        cls,
        id: Id,
        *,
        conns: tuple[str, ...],
        kvs: QtyOrMag[tuple[Float, ...]],
        kvas: QtyOrMag[Float | tuple[Float, ...]],
        xhl: QtyOrMag[Float],
        leadlag: str = "ansi",
        loadloss: QtyOrMag[Float] | None = None,
        noloadloss: QtyOrMag[Float] = 0,
        imag: QtyOrMag[Float] = 0,
        rs: QtyOrMag[Float | tuple[Float, ...]] | None = None,
        phases: int = 3,
        windings: int = 2,
        # Roseau parameters
        manufacturer: str | None = None,
        range: str | None = None,
        efficiency: str | None = None,
        cooling: str | TransformerCooling | None = None,
        insulation: str | TransformerInsulation | None = None,
    ) -> Self:
        """Create a transformer parameters object from OpenDSS "Transformer" data.

        Note that only two-winding three-phase transformers are currently supported.

        Args:
            id:
                The unique ID of the transformer parameters.

            conns:
                OpenDSS parameter: `Conns`. Connection of the windings. One of {wye | ln} for wye
                connected banks or {delta | ll} for delta (line-line) connected banks.

            kvs:
                OpenDSS parameter: `KVs`. Rated voltage of the windings kV. For 3-phase transformers,
                enter phase-to-phase kV. For single-phase transformers, enter actual winding kV
                rating.

            kvas:
                OpenDSS parameter: `KVAs`. Base kVA rating (OA rating) of the windings. Note that
                only one value is accepted as only two-winding transformers are accepted.

            xhl:
                OpenDSS parameter: `XHL`. Percent reactance high-to-low (winding 1 to winding 2).

            loadloss:
                OpenDSS parameter: `%Loadloss`. Percent Losses at rated load. Causes the %r values
                (cf. the `%Rs` parameter) to be set for windings 1 and 2.

            noloadloss:
                OpenDSS parameter: `%Noloadloss`. Percent No load losses at nominal voltage. Default
                is 0. Causes a resistive branch to be added in parallel with the magnetizing inductance.

            imag:
                OpenDSS parameter: `%Imag`. Percent magnetizing current. Default is 0. An inductance
                is used to represent the magnetizing current. This is embedded within the transformer
                model as the primitive Y matrix is being computed.

            leadlag:
                OpenDSS parameter: `LeadLag`. {Lead | Lag | ANSI | Euro} Designation in mixed
                Delta-wye connections signifying the relationship between HV to LV winding.
                Default is ANSI 30 deg lag, e.g., Dy1 of Yd1 vector group. To get typical European Dy11
                connection, specify either "lead" or "Euro".

            rs:
                OpenDSS parameter: `%Rs`. [OPTIONAL] Percent resistance of the windings on the rated
                kVA base. Only required if `loadloss` is not passed. Note that if `rs` is used along
                with `loadloss`, they have to have equivalent values. For a two-winding transformer,
                `%rs=[0.1, 0.1]` is equivalent to `%loadloss=0.2`.

            phases:
                OpenDSS parameter: `Phases`. Number of phases. Default is 3.

            windings:
                OpenDSS parameter: `Windings`. Number of windings. Default is 2. Only two-winding
                transformers are currently supported.

            manufacturer:
                The name of the manufacturer for the transformer. Informative only, it has no impact
                on the load flow.

            range:
                The name of the product range for the transformer. Informative only, it has no impact
                on the load flow.

            efficiency:
                The efficiency class of the transformer. Informative only, it has no impact on the
                load flow.

            cooling:
                The cooling class of the transformer according to IEC 60076 (ONAN, ONAF, etc.).
                Informative only, it has no impact on the load flow. The cooling class is defined by
                IEC 60076 parts 2, 11 and 15.

            insulation:
                The transformer insulation technology (dry-type, liquid-immersed, gas-filled).
                Informative only, it has no impact on the load flow.

        Returns:
            The corresponding transformer parameters object.

        Example usage::

            # DSS command:
            # New transformer.LVTR Buses=[sourcebus, A.1.2.3] Conns=[delta wye] KVs=[11, 0.4]
            # ~ KVAs=[250 250] %Rs=0.00 xhl=2.5 %loadloss=0
            tp = rlf.TransformerParameters.from_open_dss(
                id="dss-tp",
                conns=("delta", "wye"),
                kvs=(11, 0.4),
                kvas=(250, 250),  # alternatively pass a scalar `kvas=250`
                leadlag="ansi",  # (Dyn1 or Yd1) or "euro" (Dyn11 or Yd11)
                xhl=2.5,
                loadloss=0,
                noloadloss=0,  # default value used in OpenDSS
                imag=0,  # default value used in OpenDSS
                rs=0,  # redundant with `loadloss=0`
            )
        """
        # Phases
        if phases not in (1, 3):
            msg = f"Only single-phase or three-phase transformers are currently supported, got {phases} phases."
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DSS_BAD_PHASES)

        # Windings
        if windings != 2:
            # TODO convert 3-winding single-phase transformers to center tapped
            # See https://opendss.epri.com/ModelingSingle-PhaseTransformers.html
            msg = f"Only 2-winding transformers are currently supported, got windings={windings}."
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DSS_BAD_WINDINGS)
        if len(conns) != windings:
            msg = f"Expected {windings} connections, got {len(conns)}: {conns!r}"
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DSS_BAD_WINDINGS)
        whv, wlv = (c.lower() for c in conns)
        wye_names = ("wye", "ln")
        delta_names = ("delta", "ll")
        if whv in wye_names:
            whv = "Y"
        elif whv in delta_names:
            whv = "D"
        else:
            msg = f"Got unknown winding (1) connection {conns[0]!r}, expected one of ('wye', 'ln', 'delta', 'll')."
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DSS_BAD_WINDINGS)
        if wlv in wye_names:
            wlv = "yn"
        elif wlv in delta_names:
            wlv = "d"
        else:
            msg = f"Got unknown winding (2) connection {conns[1]!r}, expected one of ('wye', 'ln', 'delta', 'll')."
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DSS_BAD_WINDINGS)

        # Lead lag
        leadlag_l = leadlag.lower()
        if (whv == "D" and wlv[0] == "y") or (whv[0] == "Y" and wlv == "d"):
            if leadlag_l in ("lead", "euro"):
                clock = 11
            elif leadlag_l in ("lag", "ansi"):
                clock = 1
            else:
                msg = f"Got unknown leadlag value {leadlag!r}, expected one of ('lead', 'lag', 'ansi', 'euro')"
                logger.error(msg)
                raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DSS_BAD_WINDINGS)
        else:
            clock = 0  # TODO is leadlag used with Dd or Yy transformers?

        # Vector Group: from winding and lead-lag parameters
        vg = f"{whv}{wlv}{clock}"

        # High and low rated voltages
        if len(kvs) != windings:
            msg = f"Expected {windings} kV ratings, got {len(kvs)}: {kvs!r}"
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DSS_BAD_WINDINGS)
        uhv, ulv = kvs
        if phases == 1:
            vg = "Ii0"
            # According to the OpenDSS documentation, for 2- or 3-phase transformers, the kV ratings
            # are line-to-line, but for 1-phase transformers, the kV ratings are actual winding ratings.
            if whv[0] == "Y":
                uhv *= SQRT3
            if wlv[0] == "y":
                ulv *= SQRT3

        # Nominal power
        if not np.isscalar(kvas):
            if len(kvas) != windings:
                msg = f"Expected {windings} kVA ratings, got {len(kvas)}: {kvas!r}"
                logger.error(msg)
                raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DSS_BAD_WINDINGS)
            if (n_kvas := len(np.unique(kvas))) > 1:
                warn_external(f"Only one base kVA rating is expected, got {n_kvas}. Only the first one will be used")
            kvas = kvas[0]
        sn = kvas * 1e3

        # Load losses
        if loadloss is not None and not np.isscalar(loadloss):
            msg = f"%Loadloss must be a scalar, got {loadloss!r}"
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DSS_BAD_LOSS)
        if rs is None:
            if loadloss is None:
                raise TypeError("from_open_dss() missing 1 required keyword argument: 'loadloss' or 'rs'")
        elif np.isscalar(rs):
            rs = float(rs)
            if loadloss is None:
                loadloss = rs * windings
            elif not math.isclose(rs * windings, loadloss, abs_tol=1e-8):
                warn_external(
                    f"rs={rs} is not consistent with loadloss={loadloss} for {windings} windings. "
                    f"Only the value of loadloss will be used and rs will be ignored."
                )
        else:
            if len(rs) != windings:
                msg = f"Expected {windings} %Rs values, got {len(rs)}: {rs!r}"
                logger.error(msg)
                raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DSS_BAD_WINDINGS)
            if loadloss is None:
                loadloss = float(sum(rs))
            elif not math.isclose(sum(rs), loadloss, abs_tol=1e-8):
                warn_external(
                    f"The sum of rs={rs!r} is not equal to the value of loadloss={loadloss!r}. "
                    f"Only the value of loadloss will be used and rs will be ignored."
                )

        return cls.from_open_and_short_circuit_tests(
            id=id,
            vg=vg,
            uhv=uhv * 1e3,
            ulv=ulv * 1e3,
            sn=sn,
            p0=(noloadloss / 100) * sn,
            i0=imag / 100,
            psc=(loadloss / 100) * sn,
            vsc=math.sqrt(xhl**2 + loadloss**2) / 100,
            manufacturer=manufacturer,
            range=range,
            efficiency=efficiency,
            cooling=cooling,
            insulation=insulation,
        )

    #
    # Open and short circuit tests
    #
    @classmethod
    @ureg_wraps(
        None, (None, None, None, "V", "V", "VA", "W", "", "W", "", "Hz", "ohm", "S", None, None, None, None, None, None)
    )
    def from_open_and_short_circuit_tests(
        cls,
        id: Id,
        *,
        vg: str,
        uhv: QtyOrMag[Float],
        ulv: QtyOrMag[Float],
        sn: QtyOrMag[Float],
        p0: QtyOrMag[Float],
        i0: QtyOrMag[Float],
        psc: QtyOrMag[Float],
        vsc: QtyOrMag[Float],
        fn: QtyOrMag[Float] | None = None,
        z20: QtyOrMag[Complex] | None = None,
        ym0: QtyOrMag[Complex] | None = None,
        core: str | TransformerCore | None = None,
        manufacturer: str | None = None,
        range: str | None = None,
        efficiency: str | None = None,
        cooling: str | TransformerCooling | None = None,
        insulation: str | TransformerInsulation | None = None,
    ) -> Self:
        """Create a TransformerParameters object using the results of open-circuit and short-circuit tests.

        Args:
            id:
                A unique ID of the transformer parameters, typically its canonical name.

            vg:
                The vector group of the transformer.

                For three-phase transformers, ``Dyn11`` denotes a delta-wye connection with -30° phase
                displacement. Allowed windings are ``D`` for delta, ``Y`` for wye, ``Z`` for zigzag.

                For single-phase transformers, ``Ii0`` denotes a normal in-phase connection and
                ``Ii6`` denotes an inverted connection.

                For center-tapped transformers, ``Iii0`` denotes a normal in-phase connection and
                ``Iii6`` denotes an inverted connection.

            uhv:
                Rated phase-to-phase voltage of the HV side (V).

            ulv:
                Rated no-load phase-to-phase voltage of the LV side (V).

            sn:
                The nominal power of the transformer (VA).

            p0:
                Losses during open-circuit test (W).

            i0:
                Current during open-circuit test (%).

            psc:
                Losses during short-circuit test (W).

            vsc:
                Voltages on LV side during short-circuit test (%).

            fn:
                The nominal frequency of the transformer (Hz). Default is None. The frequency is not
                currently used in the transformer model as the transformer parameters already in Ohm
                and Siemens. It is only used when converting the transformer parameters to other
                formats, like PowerFactory.

            z20:
                The zero-sequence series impedance located at the LV side of the transformer. By
                default, it is equal to ``z2``, except for zigzag LV windings where it is estimated
                as ``0.5 * r2 + 0.15j * x2``. Only for three-phase transformers.

            ym0:
                The zero-sequence magnetizing admittance located at the HV side of the transformer,
                per winding like ``ym``. By default, it is estimated from ``core``. Only for
                three-phase transformers.

            core:
                The magnetic core of the transformer: ``"bank"`` (three single-phase units),
                ``"three-limb"`` (default), ``"four-limb"`` or ``"five-limb"``. It is only used to
                estimate ``ym0`` and has no effect when ``ym0`` is provided. Only for three-phase
                transformers.

            manufacturer:
                The name of the manufacturer for the transformer. Informative only, it has no impact
                on the load flow. It is filled automatically when the parameters when imported from
                the catalogue.

            range:
                The product range for the transformer as defined by the manufacturer. Informative
                only, it has no impact on the load flow. It is filled automatically when the
                parameters when imported from the catalogue.

            efficiency:
                The efficiency class of the transformer. Informative only, it has no impact on the
                load flow. It is filled automatically when the parameters are imported from the
                catalogue. The efficiency class used in the catalogue follows the `Eco-Design`
                requirements as defined by the `EN 50629` standard.

            cooling:
                The cooling class of the transformer according to IEC 60076 (ONAN, ONAF, etc.).
                Informative only, it has no impact on the load flow. The cooling class is defined by
                IEC 60076 parts 2, 11 and 15.

            insulation:
                The transformer insulation technology (dry-type, liquid-immersed, gas-filled).
                Informative only, it has no impact on the load flow.
        """
        # Check
        if i0 > 1.0 or i0 < 0.0:
            msg = (
                f"Invalid open-circuit test current i0={i0} for transformer parameters {id!r}. "
                f"Expected a percentage between 0 and 1."
            )
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.BAD_TRANSFORMER_PARAMETERS)
        if vsc > 1.0 or vsc < 0.0:
            msg = (
                f"Invalid short-circuit test voltage vsc={vsc} for transformer parameters {id!r}. "
                f"Expected a percentage between 0 and 1."
            )
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.BAD_TRANSFORMER_PARAMETERS)
        if psc / sn > vsc:
            msg = (
                f"Invalid short-circuit results for transformer parameters {id!r}. The following "
                f"inequality must be respected: psc/sn <= vsc, got {psc/sn=:f} and {vsc=:f}."
            )
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.BAD_TRANSFORMER_PARAMETERS)
        if i0 * sn < p0:
            logger.warning(
                f"Open-circuit results for transformer parameters {id!r} do not respect the inequality: "
                f"i0 * sn > p0. The magnetizing admittance imaginary part will be null."
            )

        z2, ym = cls._compute_zy(vg=vg, uhv=uhv, ulv=ulv, sn=sn, p0=p0, i0=i0, psc=psc, vsc=vsc)

        instance = cls(
            id=id,
            vg=vg,
            uhv=uhv,
            ulv=ulv,
            sn=sn,
            z2=z2,
            ym=ym,
            fn=fn,
            z20=z20,
            ym0=ym0,
            core=core,
            manufacturer=manufacturer,
            range=range,
            efficiency=efficiency,
            cooling=cooling,
            insulation=insulation,
        )
        instance._p0 = float(p0)
        instance._i0 = float(i0)
        instance._psc = float(psc)
        instance._vsc = float(vsc)
        instance._has_test_results = True
        return instance

    def _create_cy_transformer(self, tap: float = 1.0) -> CyTransformer:
        """Create a CyTransformer object from the transformer parameters."""
        if self.type == "three-phase":
            return CyThreePhaseTransformer(
                n1=self._n1,
                n2=self._n2,
                whv=self._whv[0],
                wlv=self._wlv[0],
                z2=self._z2,
                ym=self._ym,
                z20=self._z20,
                ym0=self._ym0,
                k=self._k * tap,
                clock=self._clock,
            )
        elif self.type == "single-phase":
            return CySingleTransformer(z2=self._z2, ym=self._ym, k=self._k * tap)
        else:
            return CyCenterTransformer(z2=self._z2, ym=self._ym, k=self._k * tap)

    def _compute_open_circuit_parameters(self) -> tuple[float, float]:
        """Compute the open-circuit test results of the transformer parameters.

        Returns:
            The values ``p0``, the losses (in W), and ``i0``, the current (in %) during open-circuit
            test.
        """
        return self._create_cy_transformer().compute_open_circuit_parameters(uhv=self._uhv, ulv=self._ulv, sn=self._sn)

    def _compute_short_circuit_parameters(self) -> tuple[float, float]:
        """Compute the short-circuit test results of the transformer parameters.

        Returns:
            The values ``psc``, the losses (in W), and ``vsc``, the voltages on LV side (in %) during
            short-circuit test.
        """
        cy_transformer = self._create_cy_transformer()
        # Ignore ym because it is ignored when computing z2 from the short-circuit test
        cy_transformer.update_transformer_parameters(z2=self._z2, ym=0j, k=self._k)
        return cy_transformer.compute_short_circuit_parameters(uhv=self._uhv, ulv=self._ulv, sn=self._sn)

    #
    # Json Mixin interface
    #
    @classmethod
    def _from_dict(cls, data: JsonDict, *, include_results: bool = True) -> Self:
        z20 = complex(*data["z20"]) if "z20" in data else None
        ym0 = complex(*data["ym0"]) if "ym0" in data else None
        if "p0" in data:
            # TODO should we validate z2 and ym if they exist?
            return cls.from_open_and_short_circuit_tests(
                id=data["id"],
                vg=data["vg"],  # Vector Group (e.g. Dyn11)
                uhv=data["uhv"],  # Rated phase-to-phase voltage of the HV side (V)
                ulv=data["ulv"],  # Rated no-load phase-to-phase voltage of the LV side (V)
                sn=data["sn"],  # Nominal power
                p0=data["p0"],  # Losses during open-circuit test (W)
                i0=data["i0"],  # Current during open-circuit test (%)
                psc=data["psc"],  # Losses during short-circuit test (W)
                vsc=data["vsc"],  # Voltages on LV side during short-circuit test (%)
                fn=data.get("fn"),  # Frequency (Hz)
                z20=z20,  # Zero-sequence series impedance (ohm)
                ym0=ym0,  # Zero-sequence magnetizing admittance (S)
                core=data.get("core"),  # The magnetic core of the transformer
                manufacturer=data.get("manufacturer"),  # The manufacturer of the transformer
                range=data.get("range"),  # The product range of the transformer
                efficiency=data.get("efficiency"),  # The efficiency class of the transformer
                cooling=data.get("cooling"),  # The cooling class of the transformer
                insulation=data.get("insulation"),  # The insulation technology of the transformer
            )
        else:
            z2 = complex(*data["z2"])
            ym = complex(*data["ym"])
            return cls(
                id=data["id"],
                vg=data["vg"],  # Vector Group (e.g. Dyn11)
                uhv=data["uhv"],  # Rated phase-to-phase voltages of the HV side (V)
                ulv=data["ulv"],  # Rated no-load phase-to-phase voltages of the LV side (V)
                sn=data["sn"],  # Nominal power
                z2=z2,  # Series impedance (ohm)
                ym=ym,  # Magnetizing admittance (S)
                fn=data.get("fn"),  # Frequency (Hz)
                z20=z20,  # Zero-sequence series impedance (ohm)
                ym0=ym0,  # Zero-sequence magnetizing admittance (S)
                core=data.get("core"),  # The magnetic core of the transformer
                manufacturer=data.get("manufacturer"),  # The manufacturer of the transformer
                range=data.get("range"),  # The product range of the transformer
                efficiency=data.get("efficiency"),  # The efficiency class of the transformer
                cooling=data.get("cooling"),  # The cooling class of the transformer
                insulation=data.get("insulation"),  # The insulation technology of the transformer
            )

    def _to_dict(self, include_results: bool) -> JsonDict:
        # Make sure z2 and ym are not numpy types (for JSON serialization)
        z2 = self._z2
        ym = self._ym
        data: JsonDict = {
            "id": self.id,
            "vg": self._vg,
            "sn": self._sn,
            "uhv": self._uhv,
            "ulv": self._ulv,
            "z2": [z2.real, z2.imag],
            "ym": [ym.real, ym.imag],
        }
        if self._core is not None:  # three-phase
            data["z20"] = [self._z20.real, self._z20.imag]
            data["ym0"] = [self._ym0.real, self._ym0.imag]
            data["core"] = self._core
        if self._fn is not None:
            data["fn"] = self._fn
        if self._has_test_results:
            data["i0"] = self._i0
            data["p0"] = self._p0
            data["psc"] = self._psc
            data["vsc"] = self._vsc
        if self._manufacturer is not None:
            data["manufacturer"] = self._manufacturer
        if self._range is not None:
            data["range"] = self._range
        if self._efficiency is not None:
            data["efficiency"] = self._efficiency
        if self._cooling is not None:
            data["cooling"] = self._cooling
        if self._insulation is not None:
            data["insulation"] = self._insulation
        return data

    def _results_to_dict(self, warning: bool, full: bool) -> NoReturn:
        msg = f"The {type(self).__name__} has no results to export."
        logger.error(msg)
        raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.JSON_NO_RESULTS)

    #
    # Catalogue Mixin
    #
    @classmethod
    def catalogue_path(cls) -> Path:
        return Path(resources.files("roseau.load_flow") / "data" / "transformers").expanduser().absolute()

    @classmethod
    @lru_cache(maxsize=1)
    def _read_catalogue_data(cls) -> pd.DataFrame:
        file = cls.catalogue_path() / "Catalogue.csv"
        return pd.read_csv(
            file,
            parse_dates=False,
            dtype={
                "name": str,
                "sn": int,
                "uhv": int,
                "ulv": int,
                "fn": int,
                "vg": str,
                "vsc": float,
                "psc": float,
                "i0": float,
                "p0": float,
                "manufacturer": str,
                "range": str,
                "efficiency": str,
                "cooling": object,
                "insulation": object,
                "material": str,
                "oil": str,
                "type": str,
                "du1": float,
                "du0.8": float,
                "eff1 100%": float,
                "eff0.8 100%": float,
                "eff1 75%": float,
                "eff0.8 75%": float,
                "notes": str,
            },
        ).fillna(
            {
                "manufacturer": "",
                "efficiency": "",
                "range": "",
                "cooling": "",
                "insulation": "",
                "oil": "",
                "material": "",
                "notes": "",
            }
        )

    @classmethod
    def catalogue_data(cls, all: bool = False) -> pd.DataFrame:
        data = cls._read_catalogue_data()
        if all:
            return data.copy()
        else:
            return data[
                [
                    "name",
                    "sn",
                    "uhv",
                    "ulv",
                    "fn",
                    "vg",
                    "vsc",
                    "psc",
                    "i0",
                    "p0",
                    "manufacturer",
                    "range",
                    "efficiency",
                    "cooling",
                    "insulation",
                    "material",
                ]
            ].copy()

    @classmethod
    def _get_catalogue(
        cls,
        name: str | re.Pattern[str] | None,
        manufacturer: str | re.Pattern[str] | None,
        range: str | re.Pattern[str] | None,
        efficiency: str | re.Pattern[str] | None,
        cooling: str | None,
        insulation: str | None,
        vg: str | re.Pattern[str] | None,
        sn: Float | None,
        uhv: Float | None,
        ulv: Float | None,
        fn: Float | None,
        raise_if_not_found: bool,
    ) -> tuple[pd.DataFrame, str]:
        # Get the catalogue data
        catalogue_data = cls.catalogue_data()

        # Filter on string/regular expressions
        query_msg_list = []
        for value, column_name, display_name, display_name_plural in (
            (name, "name", "name", "names"),
            (manufacturer, "manufacturer", "manufacturer", "manufacturers"),
            (range, "range", "range", "ranges"),
            (efficiency, "efficiency", "efficiency", "efficiencies"),
            (vg, "vg", "vector group", "vector groups"),
        ):
            if pd.isna(value):
                continue

            mask = cls._filter_catalogue_str(value=value, strings=catalogue_data[column_name])
            if raise_if_not_found and mask.sum() == 0:
                cls._raise_not_found_in_catalogue(
                    value=repr(value),
                    name=display_name,
                    name_plural=display_name_plural,
                    strings=catalogue_data[column_name],
                    query_msg_list=query_msg_list,
                )
            catalogue_data = catalogue_data.loc[mask, :]
            query_msg_list.append(f"{column_name}={value!r}")

        # Filter on enumerated types
        for value, column_name, display_name, display_name_plural, enum_class in (
            (insulation, "insulation", "insulation", "insulations", TransformerInsulation),
            (cooling, "cooling", "cooling class", "cooling classes", TransformerCooling),
        ):
            if pd.isna(value):
                continue

            enum_series = pd.Series(
                data=[
                    None if isna else enum_class(x)
                    for isna, x in zip(
                        catalogue_data[column_name].isna(), catalogue_data[column_name].values, strict=True
                    )
                ],
                index=catalogue_data.index,
            )
            try:
                mask = enum_series == enum_class(value)
            except ValueError:
                mask = pd.Series(data=False, index=catalogue_data.index)
            if raise_if_not_found and mask.sum() == 0:
                cls._raise_not_found_in_catalogue(
                    value=repr(value),
                    name=display_name,
                    name_plural=display_name_plural,
                    strings=enum_series,
                    query_msg_list=query_msg_list,
                )
            catalogue_data = catalogue_data.loc[mask, :]
            query_msg_list.append(f"{display_name}={value!r}")

        # Filter on float
        for value, column_name, display_name, display_name_plural, display_unit in (
            (sn, "sn", "nominal power", "nominal powers", "kVA"),
            (uhv, "uhv", "high voltage", "high voltages", "kV"),
            (ulv, "ulv", "low voltage", "low voltages", "kV"),
            (fn, "fn", "frequency", "frequencies", "Hz"),
        ):
            if pd.isna(value):
                continue

            mask = np.isclose(catalogue_data[column_name], value)
            if raise_if_not_found and mask.sum() == 0:
                cls._raise_not_found_in_catalogue(
                    value=f"{value / 1000:.1f} {display_unit}",
                    name=display_name,
                    name_plural=display_name_plural,
                    strings=catalogue_data[column_name].apply(lambda x: f"{x / 1000:.1f} {display_unit}"),  # noqa: B023
                    query_msg_list=query_msg_list,
                )
            catalogue_data = catalogue_data.loc[mask, :]
            query_msg_list.append(f"{column_name}={value / 1000:.1f} {display_unit}")

        return catalogue_data, ", ".join(query_msg_list)

    @classmethod
    @ureg_wraps(None, (None, None, None, None, None, None, None, None, "VA", "V", "V", "Hz", None))
    def from_catalogue(
        cls,
        name: str | re.Pattern[str] | None = None,
        *,
        manufacturer: str | re.Pattern[str] | None = None,
        range: str | re.Pattern[str] | None = None,
        efficiency: str | re.Pattern[str] | None = None,
        cooling: str | TransformerCooling | None = None,
        insulation: str | TransformerInsulation | None = None,
        vg: str | re.Pattern[str] | None = None,
        sn: QtyOrMag[Float] | None = None,
        uhv: QtyOrMag[Float] | None = None,
        ulv: QtyOrMag[Float] | None = None,
        fn: QtyOrMag[Float] | None = None,
        id: Id | None = None,
    ) -> Self:
        """Build a transformer parameters from one in the catalogue.

        Args:
            name:
                The name of the transformer to get from the catalogue. Case-insensitive literal match
                by default; wrap it in ``^...$`` for a regex, or pass a compiled pattern to set your
                own flags. The name is subject to change when the catalogue is updated. Prefer using
                the other filters.

            manufacturer:
                The name of the manufacturer to get. Matched the same way as `name`.

            range:
                The name of the product range to get. Matched the same way as `name`.

            efficiency:
                The efficiency of the transformer get. Matched the same way as `name`.

            cooling:
                The cooling class of the transformer to get (ONAN, ONAF, etc.).  See also
                :class:`~roseau.load_flow.TransformerCooling`.

            insulation:
                The insulation technology of the transformer to get (dry-type, liquid-immersed,
                gas-filled). See also :class:`~roseau.load_flow.TransformerInsulation`.

            vg:
                The vector group of the transformer to get. Matched the same way as `name`.

            sn:
                The nominal power of the transformer to get.

            uhv:
                The rated phase-to-phase voltage of the HV side of the transformer to get.

            ulv:
                The rated no-load phase-to-phase voltage of the LV side of the transformer to get.

            fn:
                The nominal frequency of the transformer to get.

            id:
                A unique ID for the created transformer parameters object (optional). If ``None``
                (default), the id of the created object will be its name in the catalogue. Note that
                this parameter is not used in the data filtering.

        Returns:
            The selected transformer. If several or no transformers fitting the filters are found in
            the catalogue, an error is raised.
        """
        # Get the catalogue data
        catalogue_data, query_info = cls._get_catalogue(
            name=name,
            manufacturer=manufacturer,
            range=range,
            efficiency=efficiency,
            cooling=cooling,
            insulation=insulation,
            vg=vg,
            sn=sn,
            uhv=uhv,
            ulv=ulv,
            fn=fn,
            raise_if_not_found=True,
        )

        try:
            cls._assert_one_found(
                found_data=catalogue_data["name"].tolist(), display_name="transformers", query_info=query_info
            )
        except RoseauLoadFlowException as e:
            if name is None and id is not None:
                e.msg += " Did you mean to filter by name instead of id?"
            raise

        # A single one has been chosen
        idx = catalogue_data.index[0]
        if id is None:
            id = catalogue_data.at[idx, "name"]
        return cls.from_open_and_short_circuit_tests(
            id=id,
            vg=catalogue_data.at[idx, "vg"],
            uhv=catalogue_data.at[idx, "uhv"],
            ulv=catalogue_data.at[idx, "ulv"],
            sn=catalogue_data.at[idx, "sn"],
            p0=catalogue_data.at[idx, "p0"],
            i0=catalogue_data.at[idx, "i0"],
            psc=catalogue_data.at[idx, "psc"],
            vsc=catalogue_data.at[idx, "vsc"],
            fn=catalogue_data.at[idx, "fn"],
            manufacturer=catalogue_data.at[idx, "manufacturer"],
            range=catalogue_data.at[idx, "range"],
            efficiency=catalogue_data.at[idx, "efficiency"],
            cooling=catalogue_data.at[idx, "cooling"],
            insulation=catalogue_data.at[idx, "insulation"],
        )

    @classmethod
    @ureg_wraps(None, (None, None, None, None, None, None, None, None, "VA", "V", "V", "Hz"))
    def get_catalogue(
        cls,
        name: str | re.Pattern[str] | None = None,
        *,
        manufacturer: str | re.Pattern[str] | None = None,
        range: str | re.Pattern[str] | None = None,
        efficiency: str | re.Pattern[str] | None = None,
        cooling: str | TransformerCooling | None = None,
        insulation: str | TransformerInsulation | None = None,
        vg: str | re.Pattern[str] | None = None,
        sn: QtyOrMag[Float] | None = None,
        uhv: QtyOrMag[Float] | None = None,
        ulv: QtyOrMag[Float] | None = None,
        fn: QtyOrMag[Float] | None = None,
    ) -> pd.DataFrame:
        """Get the catalogue of available transformers.

        You can use the parameters below to filter the catalogue. If you do not specify any
        parameter, all the catalogue will be returned.

        Args:
            name:
                An optional name to filter the output. Case-insensitive literal match by default;
                wrap it in ``^...$`` for a regex, or pass a compiled pattern to set your own flags.

            manufacturer:
                An optional manufacturer to filter the output. Matched the same way as `name`.

            range:
                An optional product range to filter the output. Matched the same way as `name`.

            efficiency:
                An optional efficiency to filter the output. Matched the same way as `name`.

            cooling:
                An optional cooling class to filter the output (ONAN, ONAF, etc.). See also
                :class:`~roseau.load_flow.TransformerCooling`.

            insulation:
                An optional transformer insulation technology to filter the output (dry-type,
                liquid-immersed, gas-filled). See also :class:`~roseau.load_flow.TransformerInsulation`.

            vg:
                An optional vector group of the transformer. Matched the same way as `name`.

            sn:
                An optional nominal power of the transformer to filter the output.

            uhv:
                An optional rated high voltage to filter the output.

            ulv:
                An optional rated no-load low voltage to filter the output.

            fn:
                An optional nominal frequency to filter the output.

        Returns:
            The catalogue data as a dataframe.
        """
        catalogue_data, _ = cls._get_catalogue(
            name=name,
            manufacturer=manufacturer,
            range=range,
            efficiency=efficiency,
            cooling=cooling,
            insulation=insulation,
            vg=vg,
            sn=sn,
            uhv=uhv,
            ulv=ulv,
            fn=fn,
            raise_if_not_found=False,
        )
        catalogue_data["sn"] /= 1000  # kVA
        catalogue_data["uhv"] /= 1000  # kV
        catalogue_data["ulv"] /= 1000  # kV
        return (
            catalogue_data[["name", "manufacturer", "range", "efficiency", "cooling", "vg", "sn", "uhv", "ulv", "fn"]]
            .rename(
                columns={
                    "name": "Name",
                    "manufacturer": "Manufacturer",
                    "range": "Product range",
                    "efficiency": "Efficiency",
                    "cooling": "Cooling class",
                    "vg": "Vector group",
                    "sn": "Nominal power (kVA)",
                    "uhv": "High voltage (kV)",
                    "ulv": "Low voltage (kV)",
                    "fn": "Frequency (Hz)",
                    # # If we ever want to display these columns
                    # "insulation": "Insulation technology",
                    # "type": "Type",
                    # "oil": "Oil",
                    # "material": "Material",
                    # "i0": "No-load current (%)",
                    # "p0": "No-load losses (W)",
                    # "psc": "Load Losses at 75°C  (W)",
                    # "vsc": "Impedance voltage (%)",
                }
            )
            .set_index("Name")
        )

    #
    # Utils
    #
    @classmethod
    def extract_windings(cls, vg: str) -> tuple[str, str, int]:
        """Extract the windings and phase displacement from a given vector group

        Args:
            vg:
                The vector group of the transformer.

                For three-phase transformers, ``Dyn11`` denotes a delta-wye connection with -30° phase
                displacement. Allowed windings are ``D`` for delta, ``Y`` for wye, ``Z`` for zigzag.

                For single-phase transformers, ``Ii0`` denotes a normal in-phase connection and
                ``Ii6`` denotes an inverted connection.

                For center-tapped transformers, ``Iii0`` denotes a normal in-phase connection and
                ``Iii6`` denotes an inverted connection.

        Returns:
            The HV winding, the LV winding, and the phase displacement.
        """
        vg_norm = vg.capitalize().replace("Yn", "YN", 1).replace("Zn", "ZN", 1)
        if vg_norm in cls.allowed_vector_groups:
            whv = vg_norm[:2] if vg_norm[1] == "N" else vg_norm[0]
            vg_norm = vg_norm.removeprefix(whv)
            wlv = vg_norm[:2] if vg_norm[1] in "in" else vg_norm[0]
            vg_norm = vg_norm.removeprefix(wlv)
            clock = int(vg_norm)
            return whv, wlv, clock
        else:
            msg = f"Invalid vector group: {vg!r}. Expected one of {sorted(cls.allowed_vector_groups)}."
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.BAD_TRANSFORMER_VECTOR_GROUP)
