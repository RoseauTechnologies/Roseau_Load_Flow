import json
import logging
from collections.abc import Iterable, Iterator, Mapping
from typing import Any, Final, Literal, NoReturn, Self, TypedDict

import shapely

from roseau.load_flow.exceptions import RoseauLoadFlowException, RoseauLoadFlowExceptionCode
from roseau.load_flow.typing import Id, JsonDict
from roseau.load_flow.utils import warn_external

logger = logging.getLogger(__name__)

RLF_MARKER: Final = "--roseau-load-flow-data--"

# PowerFactory default values
DEFAULT_TERM_VMAX: Final = 1.05
"""Default maximum voltage level for a terminal in PowerFactory."""
DEFAULT_TERM_VMIN: Final = 0.0
"""Default minimum voltage level for a terminal in PowerFactory."""
DEFAULT_GPS_COORDS: Final = shapely.Point(0.0, 0.0)
"""Default GPS coordinates for a terminal or a switch in PowerFactory."""


class FIDCounter:
    """Simple counter to generate unique FIDs for DGS elements.

    Similar to itertools.count but generates strings instead of integers.
    """

    def __init__(self, start: int = 1) -> None:
        self._counter = start

    def __iter__(self) -> Self:
        return self

    def __next__(self) -> str:
        fid = f"{self._counter}"
        self._counter += 1
        return fid


class DGSData(TypedDict):
    """Type definition for a DGS data dictionary."""

    Attributes: list[str]
    Values: list[list[str | float | None]]


class DGSRow(dict[str, Any]):
    """A row of a DGS table: the values indexed by the names of their attributes.

    A required attribute is read with ``row["name"]``, which raises an explicit error if the table
    does not have it. An optional attribute is read with ``row.get("name")``, which is None if the
    attribute is missing or null.
    """

    __slots__ = ("id", "table_name")

    def __init__(
        self,
        table_name: str,
        attributes: Iterable[str],
        values: Iterable[Any],
        id_attribute: Literal["FID", "loc_name"],
    ) -> None:
        # The rows of the exported lines may be shorter than the attributes (GPS coordinates)
        super().__init__(zip(attributes, values, strict=False))
        self.table_name = table_name
        self.id: Id = self[id_attribute]
        """The ID of the element in the network, the references between the tables always use ``FID``."""

    def __missing__(self, attribute: str) -> NoReturn:
        msg = f"The {self.table_name!r} table of the DGS data is missing the required attribute {attribute!r}."
        logger.error(msg)
        raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DGS_MISSING_REQUIRED_DATA)


type DGSTable = dict[str, DGSRow]
"""The rows of a DGS table indexed by their ``FID``."""


def read_dgs_table(
    data: Mapping[str, DGSData], name: str, *, use_name_as_id: bool = False, required: bool = False
) -> DGSTable:
    """Read a table of the DGS data.

    Args:
        data:
            The DGS data.

        name:
            The name of the table, i.e. the name of the PowerFactory class.

        use_name_as_id:
            If True, the ID of the rows is their ``loc_name``, otherwise it is their ``FID``.

        required:
            If True, raise an error if the table is missing, otherwise return an empty table.

    Returns:
        The rows of the table indexed by their ``FID``.
    """
    if name not in data:
        if not required:
            return {}
        msg = f"The DGS data is missing the required table {name!r}."
        logger.error(msg)
        raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DGS_MISSING_REQUIRED_DATA)
    id_attribute = "loc_name" if use_name_as_id else "FID"
    attributes = data[name]["Attributes"]
    rows = [DGSRow(name, attributes, values, id_attribute) for values in data[name]["Values"]]
    table = {row["FID"]: row for row in rows}
    for attribute, nb_unique in (("FID", len(table)), (id_attribute, len({row.id for row in rows}))):
        if nb_unique != len(rows):
            msg = f"{name} has non-unique {attribute} values, cannot use them as IDs."
            logger.error(msg)
            raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DGS_NON_UNIQUE_NAME)
    return table


def parse_dgs_version(data: Mapping[str, Any]) -> tuple[int, ...]:
    """Parse the version of the DGS export, warn on old versions."""
    general_data = dict(zip(data["General"]["Attributes"], zip(*data["General"]["Values"], strict=True), strict=True))
    dgs_version = general_data["Val"][general_data["Descr"].index("Version")]
    dgs_version_tuple = tuple(map(int, dgs_version.split(".")))
    if dgs_version_tuple < (6, 0):
        msg = (
            f"The DGS version {dgs_version} is too old, this may cause conversion errors. Try "
            f"updating the version before exporting."
        )
        warn_external(msg)
    return dgs_version_tuple


def parse_elm_net(data: Mapping[str, Any]) -> tuple[str, float | None]:
    if "ElmNet" not in data or not data["ElmNet"]["Values"]:
        return "Network", None
    attrs: list[str] = data["ElmNet"]["Attributes"]
    values: list[list] = data["ElmNet"]["Values"]
    index = {attr: attrs.index(attr) for attr in attrs}
    if len(values) > 1:
        msg = "Multiple elm_net values found in the DGS file, only the first one will be used."
        warn_external(msg)
    values = values[0]
    return values[index["loc_name"]], (values[index["frnom"]] if "frnom" in index else None)


def parse_extra_rlf_data(desc: str | None) -> dict[str, Any]:
    """Parse the extra data from the RLF marker in the description of an element, if any."""
    if desc is not None and desc.startswith(RLF_MARKER):
        return json.loads(desc[len(RLF_MARKER) :])
    else:
        return {}


def generate_extra_rlf_data(data: JsonDict) -> str:
    """Generate extra data to store in the description of an element."""
    return f"{RLF_MARKER}{json.dumps(data)}"


def check_typ_lne(typ_lne: DGSTable) -> None:
    """Check if the network contains line types and warn if not."""
    if not typ_lne:
        msg = (
            "The network contains lines but it is missing line types (TypLne). Please copy all line "
            "types from the library to the project before exporting otherwise a LineParameter object "
            "will be created for each line."
        )
        warn_external(msg)


def check_typ_tr2(typ_tr2: DGSTable) -> None:
    """Check if the network contains transformer types and raise an exception if not."""
    if not typ_tr2:
        msg = (
            "The network contains transformers but it is missing transformer types (TypTr2). Please "
            "copy all transformer types from the library to the project before exporting and try "
            "again."
        )
        logger.error(msg)
        raise RoseauLoadFlowException(msg=msg, code=RoseauLoadFlowExceptionCode.DGS_MISSING_REQUIRED_DATA)


def linestring_to_gps_coords(geom: shapely.Geometry | None) -> dict[str, str]:
    """Convert a LineString geometry to GPS coordinates.

    The GPS coordinates are stored in the following format:
        * ``GPScoords:SIZEROW``: Number of rows for attribute 'GPScoords'
        * ``GPScoords:SIZECOL``: Number of columns for attribute 'GPScoords'
        * ``GPScoords``: Geographical Position in deg
    """
    if geom is None:
        gps_data = {"GPScoords:SIZEROW": "0", "GPScoords:SIZECOL": "0"}
    elif isinstance(geom, shapely.LineString):
        gps_coords = geom.coords
        gps_data = {
            "GPScoords:SIZEROW": str(len(gps_coords)),
            "GPScoords:SIZECOL": "2",
        }
        for i, (lon, lat) in enumerate(gps_coords):
            gps_data[f"GPScoords:{i}:0"] = str(lat)
            gps_data[f"GPScoords:{i}:1"] = str(lon)
    else:
        raise AssertionError(f"Expected a linestring, got {type(geom).__name__}")
    return gps_data


def iter_dgs_values(dgs_data: DGSData, field: str) -> Iterator[Any]:
    """Iterate over the values of a certain field in a DGS data dictionary."""
    idx = dgs_data["Attributes"].index(field)
    yield from (v[idx] for v in dgs_data["Values"])


def get_id_to_fid_map(dgs_data: DGSData) -> dict[Any, str]:
    """Create a mapping from the ID to the FID for a DGS data dictionary."""
    fid_idx = dgs_data["Attributes"].index("FID")
    id_idx = dgs_data["Attributes"].index("loc_name")
    return {v[id_idx]: v[fid_idx] for v in dgs_data["Values"]}  # type: ignore


def gps_coords_to_point(row: DGSRow) -> shapely.Point | None:
    """Convert GPS coordinates from an ElmTerm or ElmCoup row to a Point geometry."""
    lon, lat = row.get("GPSlon"), row.get("GPSlat")
    return None if lon is None or lat is None else shapely.Point(lon, lat)


def gps_coords_to_linestring(row: DGSRow) -> shapely.LineString | None:
    """Convert GPS coordinates from an ElmLne row to a LineString geometry."""
    geometry = None
    if "GPScoords:SIZEROW" not in row:
        return geometry
    line_id = row.id
    try:
        nb_points = int(row["GPScoords:SIZEROW"])
        nb_cols = int(row["GPScoords:SIZECOL"])
        # We need at least 2 points with 2 columns (latitude and longitude)
        if nb_points == 0 or nb_cols == 0:
            pass  # nb_points is 0 -> no GPS points; nb_cols is 0 -> badly initialized GPS data by PwF
        elif nb_points == 1:
            warn_external(f"Failed to read geometry data for line {line_id!r}: it has a single GPS point.")
        else:
            assert nb_cols == 2, f"Expected 2 GPS columns (Latitude/Longitude), got {nb_cols}."
            points = [(float(row[f"GPScoords:{i}:1"]), float(row[f"GPScoords:{i}:0"])) for i in range(nb_points)]
            geometry = shapely.LineString(points)
    except Exception as e:
        warn_external(f"Failed to read geometry data for line {line_id!r}: {type(e).__name__}: {e}")
    return geometry
