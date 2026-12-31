---
myst:
  html_meta:
    description lang=en: |
      Three-phase transformers in Roseau Load Flow - Three-phase unbalanced load flow solver in a
      Python API by Roseau Technologies.
    keywords lang=en: |
      simulation, distribution grid, switch, transformers, three-phase, 3-phase, model
    # spellchecker:off
    description lang=fr: |
      Les transformateurs triphasés dans Roseau Load Flow - Solveur d'écoulement de charge triphasé
      et déséquilibré dans une API Python par Roseau Technologies.
    keywords lang=fr: |
      simulation, réseau, électrique, bus, roseau load flow, transformateurs, triphasé, modèle

# spellchecker:on
---

(three-phase-transformer)=

# Three-phase transformer

Three-phase transformers are modeled with three separate single-phase non-ideal transformers. The
windings of the individual transformers are connected with different configurations to the high
voltage (HV) side and to the low voltage (LV) side. The non-ideal transformer losses are represented
by $\underline{Z_2}$ the series impedances and $\underline{Y_{\mathrm{m}}}$ the magnetizing
admittances. Transformers with a single magnetic core are modeled by coupling the three units, as
described in [Magnetic core](#magnetic-core).

````{tab} European standards
```{image}  /_static/Transformer/European_Three_Phase_Transformer.svg
:alt: Three-phase transformer diagram
:width: 700px
:align: center
```
````

````{tab} American standards
```{image}  /_static/Transformer/American_Three_Phase_Transformer.svg
:alt: Three-phase transformer diagram
:width: 700px
:align: center
```
````

For example, the windings with a $Dyn11$ configuration are represented by the following diagram:

````{tab} European standards
```{image}  /_static/Transformer/European_Dyn11.svg
:alt: Dyn11 windings diagram
:width: 700px
:align: center
```
````

````{tab} American standards
```{image}  /_static/Transformer/American_Dyn11.svg
:alt: Dyn11 windings diagram
:width: 700px
:align: center
```
````

Notice how the neutral is accessible on the LV side of the transformer. Transformers with the
neutral not brought out are also supported by omitting the $n$ in the vector group (e.g. $Dy11$). In
this case there will be no neutral connection on the LV side.

## Winding configurations

_Roseau Load Flow_ supports 2-winding transformer configurations as defined in the IEC 60076-1
standard.

The following "Common Connections" are supported:

```{image} /_static/Transformer/Common_Connections.svg
---
alt: Common transformer connections
width: 700px
align: center
---
```

The following "Additional Connections" are also supported:

```{image} /_static/Transformer/Additional_Connections.svg
---
alt: Additional transformer connections
width: 700px
align: center
---
```

In addition to the IEC 60076-1 standard connections above, _Roseau Load Flow_ also supports the
following "untrue" _Yy_ connections that are not defined in IEC 60076-1. They are obtained from
their corresponding "true" _Yy_ group by cyclically transposing the phases on the LV side:

```{list-table}
:header-rows: 1
:align: center

* - Untrue group
  - Derived from
  - LV phase transposition
* - _Yy2_
  - _Yy6_
  - __abc__ with __bca__
* - _Yy8_
  - _Yy0_
  - __abc__ with __bca__
* - _Yy4_
  - _Yy0_
  - __abc__ with __cab__
* - _Yy10_
  - _Yy6_
  - __abc__ with __cab__
```

Note that the neutral connection is omitted in the diagrams and table above for simplicity. All
_Wye_ and _Zigzag_ connections, whether on the HV side or on the LV side, may have a neutral
connection brought out.

## Equations

The following equations are used to model 3-phase transformers:

```{math}
\left\{
  \begin{aligned}
    K_{\mathrm{UXYZ}} \cdot \underline{U_{\mathrm{XYZ}}}
    &= K_{\mathrm{VABC}} \cdot \underline{V_{\mathrm{ABC}}} - K_{\mathrm{N}} \cdot
      \underline{V_{\mathrm{N}}} \\
    K_{\mathrm{Uxyz}} \cdot M_{\mathrm{TV}}\cdot \underline{U_{\mathrm{XYZ}}} + o_r \cdot
      \underline{Z_2} \cdot
    \underline{I_{\mathrm{xyz}}}
      &= K_{\mathrm{Vabc}} \cdot \underline{V_{\mathrm{abc}}} - K_{\mathrm{n}} \cdot
        \underline{V_{\mathrm{n}}} \\
    K_{\mathrm{IABC}} \cdot \underline{I_{\mathrm{ABC}}} &= K_{\mathrm{IXYZ}} \cdot
      \left( \underline{Y_{\mathrm{m}}} \cdot \underline{U_{\mathrm{XYZ}}} + M_{\mathrm{TI}} \cdot
      \underline{I_{\mathrm{xyz}}} \right)\\
    K_{\mathrm{Iabc}} \cdot \underline{I_{\mathrm{abc}}} &= K_{\mathrm{Ixyz}} \cdot
      \underline{I_{\mathrm{xyz}}} \\
    \underline{I_{\mathrm{N}}} &= - K_{\mathrm{N}}^\top \cdot \underline{I_{\mathrm{ABC}}} \\
    \underline{I_{\mathrm{n}}} &= - K_{\mathrm{n}}^\top \cdot \underline{I_{\mathrm{abc}}}
  \end{aligned}
\right.
```

Where:

- $\underline{Z_2}$ and $\underline{Y_{\mathrm{m}}}$ are the series impedance and magnetizing
  admittance
- $o_r$ is the "orientation" variable, equals to $1$ for direct windings, i.e. windings with the
  "true" hour index in the top half of the clock, and $-1$ for inverse windings, i.e. windings with
  the "true" hour index in the bottom half of the clock.
- $\underline{V}$, $\underline{U}$, and $\underline{I}$ are the voltage and current vectors as
  shown in the diagrams above
- $M$ and $K$ are the transformation and winding matrices defined below

(magnetic-core)=

## Magnetic core

The equations above describe three independent single-phase units. In a transformer with a single
magnetic core, the fluxes of the three phases are coupled. This coupling only changes the response
of the windings to the zero-sequence, because the fluxes of the positive- and negative-sequences sum
to zero and do not need a return path. The same equations are thus used for all the transformers,
where $\underline{Z_2}$ and $\underline{Y_{\mathrm{m}}}$ are replaced by the matrices:

```{math}
\begin{aligned}
  \mathbf{\underline{Z_2}} &= \underline{Z_2} \cdot I_3 +
    \frac{\underline{Z_{2,0}} - \underline{Z_2}}{3} \cdot 1_3 1_3^\top \\
  \mathbf{\underline{Y_{\mathrm{m}}}} &= \underline{Y_{\mathrm{m}}} \cdot I_3 +
    \frac{\underline{Y_{\mathrm{m},0}} - \underline{Y_{\mathrm{m}}}}{3} \cdot 1_3 1_3^\top
\end{aligned}
```

$\underline{Z_{2,0}}$ (`z20`) and $\underline{Y_{\mathrm{m},0}}$ (`ym0`) are the zero-sequence
series impedance and magnetizing admittance of the windings. The best way to get them is a
zero-sequence test. Each of them is estimated when it is not given.

The estimation of `z20` depends on the LV winding:

- _Delta_ and _Wye_: `z20 = z2`. The zero-sequence current flows in the same windings as during the
  short-circuit test. This is exact for three single-phase units and a good approximation for a
  single magnetic core.
- _Zigzag_: $\underline{Z_{2,0}} = 0.5 \cdot R_2 + 0.15j \cdot X_2$. The zero-sequence current is
  balanced between the two halves of the LV windings of each limb and does not flow in the HV
  windings. Only the resistance of the LV windings and the small leakage between their two halves
  remain. These are typical values, valid for all the magnetic cores.

The estimation of `ym0` depends on the type of the magnetic core, given by the `core` parameter. The
default is `"three-limb"`, the most common type:

```{list-table}
:header-rows: 1
:align: center

* - `core`
  - Return path of the zero-sequence flux
  - Estimated `ym0`
* - `"bank"`
  - The core of each single-phase unit
  - $\underline{Y_{\mathrm{m}}}$
* - `"five-limb"`
  - Two return limbs
  - $\approx 7 \cdot \underline{Y_{\mathrm{m}}}$
* - `"four-limb"`
  - One return limb
  - $\approx 9 \cdot \underline{Y_{\mathrm{m}}}$
* - `"three-limb"`
  - The oil and the tank
  - $1 / (0.5j \cdot Z_{\mathrm{b}})$, i.e. a magnetizing impedance of 50%
```

where $Z_{\mathrm{b}}$ is the base impedance of the HV windings. The value of three-limb cores is the
typical value of IEC 60076-8. The values of four- and five-limb cores assume typical core dimensions
and unsaturated return limbs. They overestimate the zero-sequence voltage when it exceeds about 40%
of the rated voltage. `core` does not change `z20` and has no effect when `ym0` is given.

```{warning}
Set `core` if you know that a star-star transformer is not of the three-limb type, for example a bank
of single-phase units or the five-limb and triplex designs that are common in North America. The
voltage unbalance of _Yyn_ transformers is much higher with these cores, and the default value would
hide it.
```

The core has a strong influence on star-star transformers when the zero-sequence current cannot flow
on the HV side, e.g. _Yyn_ transformers. It has little to no influence when it can circulate in a
delta winding, when it is canceled by a zigzag winding or when it flows in a well earthed HV network
(_YNyn_ transformers).

```python
import roseau.load_flow as rlf

tp = rlf.TransformerParameters.from_open_and_short_circuit_tests(
    id="Yyn0 250kVA five-limb",
    vg="Yyn0",
    sn=250e3,
    uhv=20e3,
    ulv=400,
    i0=1 / 100,
    p0=300,
    psc=3250,
    vsc=4 / 100,
    core="five-limb",  # <--- "three-limb" by default
)
```

## Matrices

Let $I_3$ be the identity matrix
$\begin{pmatrix} 1 & 0 & 0 \\ 0 & 1 & 0 \\ 0 & 0 & 1 \end{pmatrix}$, $S_3$ be the shifting matrix
$\begin{pmatrix} 0 & 1 & 0 \\ 0 & 0 & 1 \\ 1 & 0 & 0 \end{pmatrix}$, and $S_3^T$ be its transpose.
Also, let $0_3$ be the null vector $\begin{pmatrix} 0 \\ 0 \\ 0 \end{pmatrix}$ and $1_3$ be the
vector $\begin{pmatrix} 1 \\ 1 \\ 1 \end{pmatrix}$. The following matrices are used to model the
winding configurations described above:

### Transformation matrices

```{list-table}
:class: borderless
:header-rows: 1
:stub-columns: 2
:align: center

* - Windings
  - Clock numbers
  - $M_{\mathrm{TV}}$
  - $M_{\mathrm{TI}}$

* - _Dd_, _Yy_, _Dy_, _Yd_
  - _all_
  - $k I_3$
  - $-k I_3$

* - _Dz_, _Yz_
  - 4,5,10,11
  - $k I_3$
  - $-k (I_3 - S_3^T)$

* - _Dz_, _Yz_
  - 0,6,1,2,7,8
  - $k I_3$
  - $-k (I_3 - S_3)$
```

Where $k$ is the transformation ratio of the internal transformers defined as:

```{list-table}
:class: borderless
:header-rows: 1
:stub-columns: 1
:align: center

* - Windings
  - $k$
* - Dy, Yz
  - $\dfrac{U_{\mathrm{LV}}}{\sqrt{3} \cdot U_{\mathrm{HV}}}$
* - Dd, Yy
  - $\dfrac{U_{\mathrm{LV}}}{U_{\mathrm{HV}}}$
* - Yd
  - $\dfrac{\sqrt{3} \cdot U_{\mathrm{LV}}}{U_{\mathrm{HV}}}$
* - Dz
  - $\dfrac{U_{\mathrm{LV}}}{3 \cdot U_{\mathrm{HV}}}$
```

### HV winding matrices

```{list-table}
:class: borderless
:header-rows: 1
:stub-columns: 2
:align: center

* - HV Winding
  - Clock numbers
  - $K_{\mathrm{VABC}}$
  - $K_{\mathrm{UXYZ}}$
  - $K_{\mathrm{IABC}}$
  - $K_{\mathrm{IXYZ}}$
  - $K_{\mathrm{N}}$

* - _D_
  - 0,6,4,5,10,11
  - $I_3 - S_3$
  - $I_3$
  - $I_3$
  - $I_3 - S_3^T$
  - $0_3$

* - _D_
  - 1,2,7,8
  - $I_3 - S_3^T$
  - $I_3$
  - $I_3$
  - $I_3 - S_3$
  - $0_3$

* - _Y_
  - _all_
  - $I_3$
  - $I_3$
  - $I_3$
  - $I_3$
  - $1_3$
```

### LV winding matrices

```{list-table}
:class: borderless
:header-rows: 1
:stub-columns: 2
:align: center

* - LV Winding
  - Clock numbers
  - $K_{\mathrm{Vabc}}$
  - $K_{\mathrm{Uxyz}}$
  - $K_{\mathrm{Iabc}}$
  - $K_{\mathrm{Ixyz}}$
  - $K_{\mathrm{n}}$
* - _d_
  - 0,6,1,2,7,8
  - $I_3 - S_3$
  - $I_3$
  - $I_3$
  - $I_3 - S_3^T$
  - $0_3$

* - _d_
  - 4,5,10,11
  - $I_3 - S_3^T$
  - $I_3$
  - $I_3$
  - $I_3 - S_3$
  - $0_3$

* - _y_
  - 0,6,1,5,7,11
  - $I_3$
  - $I_3$
  - $I_3$
  - $I_3$
  - $1_3$

* - _y_
  - 2,8 _(untrue)_
  - $S_3$
  - $I_3$
  - $I_3$
  - $S_3^T$
  - $1_3$

* - _y_
  - 4,10 _(untrue)_
  - $S_3^T$
  - $I_3$
  - $I_3$
  - $S_3$
  - $1_3$

* - _z_
  - 0,6,1,2,7,8
  - $I_3$
  - $I_3 - S_3^T$
  - $I_3$
  - $I_3$
  - $1_3$

* - _z_
  - 4,5,10,11
  - $I_3$
  - $I_3 - S_3$
  - $I_3$
  - $I_3$
  - $1_3$
```

## Example

The following example shows a 160kVA MV/LV transformer with a $Dyn11$ configuration that connects a
voltage source on the MV network to a load on the LV network.

```python
import functools as ft
import numpy as np
import roseau.load_flow as rlf

# Create a MV bus
bus_mv = rlf.Bus(id="bus_mv", phases="abc")

# Create a LV bus
bus_lv = rlf.Bus(id="bus_lv", phases="abcn")

# Set the potential references of the MV and LV networks
pref_mv = rlf.PotentialRef(id="pref_mv", element=bus_mv)
pref_lv = rlf.PotentialRef(id="pref_lv", element=bus_lv)

# Create a voltage source and connect it to the MV bus
vs = rlf.VoltageSource(id="vs", bus=bus_mv, voltages=20e3)

# Create a MV/LV transformer
tp = rlf.TransformerParameters.from_open_and_short_circuit_tests(
    id="SE Minera A0Ak 100kVA",
    vg="Dyn11",
    sn=100.0 * 1e3,
    uhv=20e3,
    ulv=400.0,
    i0=0.5 / 100,
    p0=145.0,
    psc=1250.0,
    vsc=4.0 / 100,
)
transformer = rlf.Transformer(
    id="transfo",
    bus_hv=bus_mv,
    bus_lv=bus_lv,
    phases_hv="abc",
    phases_lv="abcn",
    parameters=tp,
    tap=1.025,
)

# Create a balanced constant-power 9kW LV load (3kW per phase)
load = rlf.PowerLoad(id="load", bus=bus_lv, phases="abcn", powers=3e3)

# Create the network and solve the load flow
en = rlf.ElectricalNetwork.from_element(bus_mv)
en.solve_load_flow()

# The current flowing into the transformer from the MV bus
en.res_transformers[["current_hv"]].dropna().transform(
    [np.abs, ft.partial(np.angle, deg=True)]
)
# |                  |   ('current_hv', 'absolute') |   ('current_hv', 'angle') |
# |:-----------------|-----------------------------:|--------------------------:|
# | ('transfo', 'a') |                     0.275904 |                  -38.8165 |
# | ('transfo', 'b') |                     0.275904 |                 -158.817  |
# | ('transfo', 'c') |                     0.275904 |                   81.1835 |

# The current flowing into the transformer from the LV bus
en.res_transformers[["current_lv"]].transform([np.abs, ft.partial(np.angle, deg=True)])
# |                  |   ('current_lv', 'absolute') |   ('current_lv', 'angle') |
# |:-----------------|-----------------------------:|--------------------------:|
# | ('transfo', 'a') |                 12.6872      |                  179.813  |
# | ('transfo', 'b') |                 12.6872      |                   59.8133 |
# | ('transfo', 'c') |                 12.6872      |                  -60.1867 |
# | ('transfo', 'n') |                  2.25156e-13 |                  -80.4634 |

# The voltages at the buses of the network
en.res_buses_voltages[["voltage"]].transform([np.abs, ft.partial(np.angle, deg=True)])
# |                  |   ('voltage', 'absolute') |   ('voltage', 'angle') |
# |:-----------------|--------------------------:|-----------------------:|
# | ('bus_mv', 'ab') |                 20000     |               0        |
# | ('bus_mv', 'bc') |                 20000     |            -120        |
# | ('bus_mv', 'ca') |                 20000     |             120        |
# | ('bus_lv', 'an') |                   236.459 |              -0.186695 |
# | ('bus_lv', 'bn') |                   236.459 |            -120.187    |
# | ('bus_lv', 'cn') |                   236.459 |             119.813    |
```
