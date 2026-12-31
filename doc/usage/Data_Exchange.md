---
myst:
  html_meta:
    description lang=en: |
      Roseau Load Flow data exchange formats: Save/Load a network (JSON); convert from Power Factory
      (DGS), OpenDSS, etc.
    keywords lang=en: simulation, distribution grid, Power Factory, OpenDSS, JSON
    # spellchecker:off
    description lang=fr: |
      Conversion vers Roseau Load Flow: Enregistrer/Charger un réseau au format JSON, convertir
      depuis Power Factory (DGS) et OpenDSS.
    keywords lang=fr: simulation, réseau, électrique, Power Factory, OpenDSS, JSON
    # spellchecker:on
---

(data-exchange)=

# Data Exchange

`roseau-load-flow` provides some converters for data exchange from other known power system
simulation tools.

(data-exchange-power-factory)=

## Power Factory

Importing PowerFactory networks in `roseau-load-flow` can be done using the
_DIgSILENT Interface for Geographical Information Systems_ (DGS) JSON format.

The following components are currently supported:

| Name       | Description                | RLF Element              |
| ---------- | -------------------------- | ------------------------ |
| ElmXnet    | External Grid              | VoltageSource            |
| ElmTerm    | Terminal                   | Bus                      |
| StaCubic   | Cubicle                    | N/A                      |
| ElmTr2     | 2-Winding Transformer      | Transformer              |
| TypTr2     | 2-Winding Transformer Type | TransformerParameters    |
| ElmCoup    | Switch                     | Switch                   |
| ElmVoltreg | Step-Voltage Regulator     | VoltageRegulator         |
| TypVoltreg | Step-Voltage Regulator Type | RegulatorParameters     |
| ElmLne     | Line/Cable                 | Line                     |
| TypLne     | Line/Cable Type            | LineParameters           |
| ElmLodLV   | Load, low voltage          | PowerLoad (P>=0)         |
| ElmLodmv   | Load, medium voltage       | PowerLoad (P>=0 or P\<0) |
| ElmLod     | General load               | PowerLoad (P>=0)         |
| ElmGenStat | Static Generator           | PowerLoad (P\<=0)        |
| ElmPvsys   | PV System                  | PowerLoad (P\<=0)        |

### Export from PowerFactory

`roseau-load-flow` provides an "Export Definition Folder" to configure the DGS export in the form of
a `pfd` file called `DGS-RLF.pfd`. This file contains a "Monitor Variable" (`IntMon`) object for
each class that should be exported.

Use the
{meth}`ElectricalNetwork.dgs_export_definition_folder_path() <roseau.load_flow.ElectricalNetwork.dgs_export_definition_folder_path>`
method to get the location of this file:

```pycon
>>> print(rlf.ElectricalNetwork.dgs_export_definition_folder_path())
/home/my_user/my_project/.venv/lib/python3.12/site-packages/roseau/load_flow/data/io/DGS-RLF.pfd
```

Then drag-and-drop this file into your PowerFactory project to use it as "Export Definition Folder".

With the folder now available in PowerFactory, make sure you have your project activated then export
the network to DGS, click on the `File` menu then hover over `Export` and choose `DGS Format...`
from the list like so:

```{image} /_static/IO/DGS_How_To_Export.webp
---
alt: Screenshot showing PowerFactory's "File/Export/DGS Format..." menu
width: 500px
align: center
---
```

A "DGS-Export" window will open, set the "Export Options" and "Export Definition" as shown in the
following picture:

```{image} /_static/IO/DGS_Export_Window.webp
---
alt: Screenshot showing PowerFactory's "DGS-Export" window
width: 800px
align: center
---
```

Note that the "Variable Sets" field in the "Export Definition" section is set to the `DGS-RLF` file
provided by `roseau-load-flow`.

Click on `Execute` to finish the export.

(PowerFactory-External-References)=

#### External references

Projects that reference external types, such as the types of the global DIgSILENT library, are not
supported: a project must contain all the types that its elements reference for them to be included
in the DGS export.

To copy the external types into the project, first deactivate the project, then open the Data
Manager, right-click on the project, hover over `External References` and choose
`Pack External References` like so:

```{image} /_static/IO/DGS_Pack_External_References.webp
---
alt: Screenshot showing PowerFactory's "External References/Pack External References" menu
width: 700px
align: center
---
```

Use `Check for External References` from the same menu to list the external references of the
project.

```{warning}
Packing the external references modifies the project: the external types are copied into the
project and its elements reference these copies instead. To keep the original project unchanged,
make a copy of it first and pack the external references of the copy.
```

### Import into Roseau Load Flow

To import a PowerFactory network in `roseau-load-flow`, use the
{meth}`ElectricalNetwork.from_dgs_file() <roseau.load_flow.ElectricalNetwork.from_dgs_file>` method:

<!-- "my_dgs_network.json" is "roseau/load_flow/tests/data/dgs/Full_Example.json" -->

```pycon
>>> rlf.ElectricalNetwork.from_dgs_file("my_dgs_network.json")
<ElectricalNetwork: 4 buses, 2 lines, 1 transformer, 0 switches, 6 loads, 1 source, 1 ground, 2 potential refs, 1 ground connection>
```

### Limitations

Please note that there are some limitations in the supported features:

- **Required elements**: the network is expected to have at least one of the following elements:
  - _External Grid_ (`ElmXnet`)
  - _Terminal_ (`ElmTerm`)
  - _Cubicle_ (`StaCubic`)
- **Three-phase networks only**: the terminals must have the `ABC` or `ABC-N` phase technology
  and the switches must have three phases. Single-phase and two-phase elements are not supported
  yet (an error is raised);
- **External types**: the types referenced by the elements must be stored in the project, see
  [above](PowerFactory-External-References);
- **Ignored elements**: elements that are not mentioned in the table above are ignored;
- **Ignored attributes**: functionality that is not yet available in `roseau-load-flow` is ignored;
- **Earthing of the external grids**: when its terminal has a neutral, the star point of an
  external grid is earthed (`cgnd`) through the neutral of its terminal if it is connected to it
  (`iintgnd`), as in PowerFactory. Otherwise, the voltage source has its own floating neutral,
  earthed directly if its star point is earthed;
- **Step-voltage regulators**: see [below](PowerFactory-Regulators).

### Lines and Transformers

In addition to the DGS import support, `roseau-load-flow` supports creating lines and transformers
parameters from PowerFactory data. This is useful when you don't want to import a whole network but
would like to use some of the lines and transformers models you have in a power factory project.

(PowerFactory-Lines)=

#### Lines

To create line parameters from a PowerFactory Line Type (`TypLne`) object, use the
{meth}`LineParameters.from_power_factory() <roseau.load_flow.LineParameters.from_power_factory>` method.

The parameters of a line type can be found in two different panels on the graphical user interface
of PowerFactory:

- the "Basic Data" panel as shown in the figure below

  ```{image} /_static/IO/DGS_Line_Basic_Data.webp
  ---
  alt: Line basic data panel
  align: center
  ---
  ```

- the "Load Flow" panel as shown in the figure below

  ```{image} /_static/IO/DGS_Line_Load_Flow.webp
  ---
  alt: Line load flow panel
  align: center
  ---
  ```

The data on these two screenshots translate to:

```pycon
>>> rlf.LineParameters.from_power_factory(
...     id="NA2YSY 1x95rm 12/20kV it",
...     r0=rlf.Q_(1.29, "ohm/km"),  # Parameters per Length Zero Sequence, "Basic data"
...     r1=rlf.Q_(0.3225, "ohm/km"),  # Parameters per Length 1,2 Sequence, "Basic data"
...     x0=rlf.Q_(0.502654, "ohm/km"),  # Parameters per Length Zero Sequence, "Basic data"
...     x1=rlf.Q_(0.125663, "ohm/km"),  # Parameters per Length 1,2 Sequence, "Basic data"
...     b0=rlf.Q_(75.05265, "uS/km"),  # Parameters per Length Zero Sequence, "Load Flow"
...     b1=rlf.Q_(72.25663, "uS/km"),  # Parameters per Length 1,2 Sequence, "Load Flow"
...     nphase=3,  # Phases, "Basic Data"
...     nneutral=0,  # Number of Neutrals, "Basic Data"
...     inom=rlf.Q_(0.235, "kA"),  # Rated Current, "Basic Data"
...     cohl="Cable",  # Cable/OHL, "Basic Data"
...     conductor="Al",  # Conductor Material, "Load Flow"
... )
```

(PowerFactory-Transformers)=

#### Transformers

To create transformer parameters from a PowerFactory 2-Winding Transformer Type (`TypTr2`) object,
use the
{meth}`TransformerParameters.from_power_factory() <roseau.load_flow.TransformerParameters.from_power_factory>`
method.

The parameters of a 2-winding transformer can be found in two different panels on the graphical user
interface of PowerFactory:

- the "Basic Data" panel as shown in the figure below

  ```{image} /_static/IO/DGS_Two_Winding_Three_Phase_Transformer_Basic_Data.webp
  ---
  alt: Two winding three-phase transformer basic data panel
  align: center
  ---
  ```

- the "Load Flow" panel as shown in the figure below

  ```{image} /_static/IO/DGS_Two_Winding_Three_Phase_Transformer_Load_Flow.webp
  ---
  alt: Two winding three-phase transformer load flow panel
  align: center
  ---
  ```

The data on these two screenshots translate to:

```pycon
>>> tp = rlf.TransformerParameters.from_power_factory(
...     id="0.315 MVA 20/0.4 kV Dyn11 ASEA",
...     tech="three-phase",  # Technology, "Basic Data"
...     sn=rlf.Q_(0.315, "MVA"),  # Rated Power, "Basic Data"
...     uhv=rlf.Q_(20, "kV"),  # Rated Voltage HV-Side, "Basic Data"
...     ulv=rlf.Q_(0.4, "kV"),  # Rated Voltage LV-Side, "Basic Data"
...     vg_hv="D",  # Vector Group HV-Side, "Basic Data"
...     vg_lv="yn",  # Vector Group LV-Side, "Basic Data"
...     phase_shift=11,  # Vector Group Phase Shift, "Basic Data"
...     uk=rlf.Q_(6, "%"),  # Positive Sequence Impedance Short-Circuit Voltage, "Basic Data"
...     pc=rlf.Q_(4, "kW"),  # Positive Sequence Impedance Copper Losses, "Basic Data"
...     curmg=rlf.Q_(0.333343, "%"),  # Magnetizing Impedance - No Load Current, "Load Flow"
...     pfe=rlf.Q_(1.05, "kW"),  # Magnetizing Impedance - No Load Losses, "Load Flow"
... )
```

The zero-sequence parameters are optional. They are also read from the DGS files:

- `uk0` and `ur0` (`uk0tr` and `ur0tr` in PowerFactory) give the zero-sequence series impedance
  `z20`. When `uk0` is zero or missing, the zero-sequence parameters take their default values;
- `zx0` and `rtox0` (`zx0hl_n` and `rtox0_n` in PowerFactory) give the zero-sequence magnetizing
  admittance `ym0`. When `zx0` is zero or missing, `ym0` takes its default value. They are ignored
  when the transformer has a delta winding, like in PowerFactory.

The distribution of the zero-sequence leakage impedance between the windings (`zx0hl_h`) is not
modelled: the magnetizing admittance is located on the HV side. The zero-sequence impedance seen from
the LV side of _Yyn_ transformers is thus overestimated by the HV share of `uk0`. See
[Magnetic core](../models/Transformer/Three_Phase_Transformer.md#magnetic-core) for the description of
the zero-sequence parameters.

(PowerFactory-Regulators)=

#### Voltage regulators

PowerFactory's step-voltage regulators (`ElmVoltreg`) and their types (`TypVoltreg`) are imported as
{class}`~roseau.load_flow.VoltageRegulator` and {class}`~roseau.load_flow.RegulatorParameters`
objects:

- the "Star, 3-phase" and "Star, 3 x 1-phase" configurations give `"wye"` regulators with the
  phases `"abcn"`, which need a neutral on both of their terminals. The star point of the regulator
  is earthed (`cgnd`) through its source-side neutral. The single tap controller of the "Star,
  3-phase" configuration is read as three independent units, with a warning;
- the "Closed delta, 3 x 1-phase" configuration gives `"closed-delta"` regulators with the phases
  `"abc"`. Only the lagging connection is modelled: a leading closed delta is imported as a lagging
  one, with a warning;
- every unit regulates its own voltage at the voltage setpoint (`usetp`), its tap being continuous.
  Ganged taps, discrete tap changers, line drop compensation and reverse power operation are not
  modelled (a warning is emitted). The open-delta configuration and the regulators without
  automatic tap changing are not supported (an error is raised);
- a Type B regulator is approximated with the tap ratio law of a Type A regulator, with a warning.

To create regulator parameters from a PowerFactory Step-Voltage Regulator Type (`TypVoltreg`)
object, use the
{meth}`RegulatorParameters.from_power_factory() <roseau.load_flow.RegulatorParameters.from_power_factory>`
method:

```pycon
>>> rp = rlf.RegulatorParameters.from_power_factory(
...     id="Step-Voltage Regulator Type",
...     un=rlf.Q_(20, "kV"),  # Rated Voltage
...     in_=rlf.Q_(300, "A"),  # Rated Current
...     pc_reg=rlf.Q_(10, "%"),  # Voltage Regulation Range (+/-)
...     uk=rlf.Q_(1, "%"),  # Short-Circuit Voltage
...     pcu=rlf.Q_(2, "kW"),  # Copper Losses (of each unit)
...     config="Closed delta, 3 x 1-phase",  # Configuration (lagging connection)
... )
```

The voltages and taps of the imported regulators match PowerFactory's load flow results, within
PowerFactory's own regulation tolerance.

```{note}
To export step-voltage regulators from PowerFactory, the "Export Definition Folder" used for the DGS
export must contain the `ElmVoltreg` and `TypVoltreg` classes.
```

## OpenDSS

`roseau-load-flow` supports creating lines and transformers from OpenDSS data.

(OpenDSS-Lines)=

### Lines

To create line parameters from an OpenDSS `LineCode` object, use the
{meth}`LineParameters.from_open_dss() <roseau.load_flow.LineParameters.from_open_dss>` method. For
example, the DSS command `New linecode.240sq nphases=3 R1=0.127 X1=0.072 R0=0.342 X0=0.089 units=km`
translates to:

```pycon
>>> lp = rlf.LineParameters.from_open_dss(
...     id="240sq",
...     nphases=3,  #  creates 3x3 Z,Y matrices
...     r1=Q_(0.127, "ohm/km"),
...     x1=Q_(0.072, "ohm/km"),
...     r0=Q_(0.342, "ohm/km"),
...     x0=Q_(0.089, "ohm/km"),
...     c1=Q_(3.4, "nF/km"),  # default value used in OpenDSS code
...     c0=Q_(1.6, "nF/km"),  # default value used in OpenDSS code
... )
```

(OpenDSS-Transformers)=

### Transformers

To create a transformer from an OpenDSS 2-winding `Transformer` object, use the
{meth}`TransformerParameters.from_open_dss() <roseau.load_flow.TransformerParameters.from_open_dss>`
method to create the transformer parameters. For example, the DSS command:

```python
DSSText.Command = "New transformer.LVTR Buses=[sourcebus, A.1.2.3] Conns=[delta wye] KVs=[11, 0.4] KVAs=[250 250] %Rs=0.00 xhl=2.5 %loadloss=0 "
```

translates to:

```pycon
>>> tp_dss = rlf.TransformerParameters.from_open_dss(
...     id="LVTR-parameters",
...     conns=("delta", "wye"),
...     kvs=(11, 0.4),
...     kvas=(250, 250),  # alternatively pass a scalar `kvas=250`
...     leadlag="ansi",  # (Dyn1) or "euro" (Dyn11)
...     xhl=2.5,
...     loadloss=0,
...     noloadloss=0,  # default value used in OpenDSS
...     imag=0,  # default value used in OpenDSS
...     rs=0,  # redundant with `loadloss=0`
... )
>>> transformer = rlf.Transformer(
...     id="LVTR",
...     bus_hv=sourcebus,  # supposedly created already
...     bus_lv=A,  # supposedly created already
...     parameters=tp_dss,
... )
```

(data-exchange-rlf)=

## Roseau Load Flow (JSON)

`roseau-load-flow` defines a proprietary JSON format for the serialization of electrical networks.
To write an electrical network to a file, use the
{meth}`ElectricalNetwork.to_json() <roseau.load_flow.ElectricalNetwork.to_json>` method:

```pycon
>>> en.to_json("my_network.json")
```

```{warning}
The `to_json` method will overwrite the file if it already exists.
```

To load the network from a JSON file, use the
{meth}`ElectricalNetwork.from_json() <roseau.load_flow.ElectricalNetwork.from_json>` method.

```pycon
>>> en = rlf.ElectricalNetwork.from_json("my_network.json")
```

By default, the `to_json` and `from_json` methods will include the load flow results if they are
available and valid. If you want to save/load the network without the results, you can pass
`include_results=False` to these methods.

Calling the `to_json()` method on a network with invalid results (say after an element has been
modified) will raise an exception. In this case, you can use the `include_results=False` option to
ignore the results, or you can call the `solve_load_flow()` method to update the results before
saving the network.

You can include data specific to your tool in the JSON file using the
{meth}`ElectricalNetwork.tool_data <roseau.load_flow.ElectricalNetwork.tool_data>` attribute. The
data has to be **JSON serializable** and is stored in a `tool` field in the JSON file. For example,
you can add data like this:

```pycon
>>> en.tool_data.add(
...     "rlf-extension",
...     {
...         "version": "1.0",
...         "last_modified": "2025-01-01",
...         "author": "John Doe",
...         "network_id": "EN-12345",
...     },
... )
```

This will add a `tool` field in the JSON file with the following content:

```json
{
  "tool": {
    "rlf-extension": {
      "version": "1.0",
      "last_modified": "2025-01-01",
      "author": "John Doe",
      "network_id": "EN-12345"
    }
  }
}
```

The tool data can be accessed later when loading the network:

```pycon
>>> en.tool_data["rlf-extension"]
{'version': '1.0',
 'last_modified': '2025-01-01',
 'author': 'John Doe',
 'network_id': 'EN-12345'}
```

```{important}
We do not recommend modifying the JSON file manually. The content of the JSON file is not
guaranteed to be stable across different versions of the library and should be considered an
implementation detail. Any changes to the JSON file should be done through the
`ElectricalNetwork` object otherwise it may lead to unexpected behavior.
```
