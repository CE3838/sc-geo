import math

import pytest

from extract import patterns as p
from model.units import Lexicon


# --- Munsell -----------------------------------------------------------------

@pytest.mark.parametrize("text,hue,value,chroma", [
    ("2.5Y 4/3", "2.5Y", 4, 3),
    ("olive brown (2.5Y 4/3)", "2.5Y", 4, 3),
    ("10YR5/6", "10YR", 5, 6),
    ("10 YR 6/3", "10YR", 6, 3),
    ("5GY 4/1", "5GY", 4, 1),
    ("N 2.5/", "N", 2.5, 0),
    ("7.5yr 3/2", "7.5YR", 3, 2),
])
def test_munsell(text, hue, value, chroma):
    m = p.munsell(text)
    assert (m["hue"], m["value"], m["chroma"]) == (hue, value, chroma)
    assert m["notation"].startswith(hue)


def test_munsell_rejects_non_colors():
    assert p.munsell("gray sand") is None
    assert p.munsell("12 ft") is None


# --- lengths -----------------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("12 ft", (12.0, 12.0)),
    ("12 feet", (12.0, 12.0)),
    ("3.5 m", (3.5 / 0.3048, 3.5 / 0.3048)),
    ("10-15 feet", (10.0, 15.0)),
    ("10 to 15 ft thick", (10.0, 15.0)),
    ("about 1,200 ft", (1200.0, 1200.0)),
    ("6 in.", (0.5, 0.5)),
    ("40 cm", (40 / 30.48, 40 / 30.48)),
    ("5' 6\"", (5.5, 5.5)),
    ("12'", (12.0, 12.0)),
    ("2 to 4 meters", (2 / 0.3048, 4 / 0.3048)),
    ("as much as 30 ft", (None, 30.0)),
    ("more than 100 feet", (100.0, None)),
])
def test_length_ft(text, expected):
    r = p.length_ft(text)
    got = (r["min_ft"], r["max_ft"])
    for a, b in zip(got, expected):
        assert (a is None and b is None) or math.isclose(a, b, rel_tol=1e-6)


def test_length_several_values_give_their_span():
    r = p.length_ft("24 ft thick in the type section; maximum observed thickness of 74 ft")
    assert (r["min_ft"], r["max_ft"]) == (24.0, 74.0)
    assert r["values_ft"] == [24.0, 74.0]
    r = p.length_ft("0.5 m to 2 ft")
    assert r["min_ft"] == pytest.approx(0.5 / 0.3048) and r["max_ft"] == 2.0


@pytest.mark.parametrize("text,lo,hi", [
    ("6 ft 6 in.", 6.5, 6.5),
    ("4 ft 0 in.", 4.0, 4.0),
    ("2 ft. 6 in.", 2.5, 2.5),
    ("6'6\"", 6.5, 6.5),
    ("6′ 6″", 6.5, 6.5),
    ("6 feet 6 inches", 6.5, 6.5),
    ("1 foot 3 inches thick", 1.25, 1.25),
    ("6 ft 6 in thick", 6.5, 6.5),
    ("1,200 ft 6 in.", 1200.5, 1200.5),
    ("6 ft 6 in. to 8 ft 3 in.", 6.5, 8.25),
    ("6 ft 6 in. to 8 ft", 6.5, 8.0),
    ("6 ft 6 in.-8 ft 3 in.", 6.5, 8.25),
    ("about 3 ft 9 in.", 3.75, 3.75),
    ("as much as 5 ft 6 in.", None, 5.5),
    ("6 in.", 0.5, 0.5),
    ("120 ft", 120.0, 120.0),
    ("2-3 ft", 2.0, 3.0),
])
def test_length_feet_and_inches_is_one_length(text, lo, hi):
    r = p.length_ft(text)
    assert r["min_ft"] == (pytest.approx(lo) if lo is not None else None)
    assert r["max_ft"] == (pytest.approx(hi) if hi is not None else None)
    assert "values_ft" not in r


def test_length_feet_and_inches_keeps_unit_and_flags():
    r = p.length_ft("6 ft 6 in.")
    assert r == {"min_ft": 6.5, "max_ft": 6.5, "unit": "ft", "approximate": False}
    assert p.length_ft("about 6 ft 6 in.")["approximate"] is True


@pytest.mark.parametrize("text,values", [
    ("10 ft; 6 in. of clay", [10.0, 0.5]),     # two separate lengths, not one
    ("10 ft, 6 in. thick", [10.0, 0.5]),
    ("3 ft and 2 in.", [3.0, 2 / 12]),
    ("10 ft 14 in.", [10.0, 14 / 12]),
    ("3 ft 2 in places", [3.0, 2 / 12]),       # 'in' as a word: left as before         # 14 inches is not the inch part of a length
    ("24 ft thick in the type section; maximum 74 ft", [24.0, 74.0]),
])
def test_length_separate_values_are_not_merged(text, values):
    r = p.length_ft(text)
    assert r["values_ft"] == pytest.approx(values)
    assert (r["min_ft"], r["max_ft"]) == pytest.approx((min(values), max(values)))


def test_degrees_minutes_seconds_are_not_feet_and_inches():
    for text in ("lat 34°19'45\" N.", "33° 41’ 08.55”", "78° 58’ 52.60”"):
        assert p._join_ft_in(text) == text


def test_length_ordinary_ranges_unchanged():
    assert (p.length_ft("10 to 15 ft")["min_ft"], p.length_ft("10 to 15 ft")["max_ft"]) == (10.0, 15.0)
    r = p.length_ft("6 to 8 in.")
    assert (r["min_ft"], r["max_ft"]) == pytest.approx((0.5, 8 / 12))
    r = p.length_ft("6 ft to 8 in.")  # a range written oddly stays a range, not one length
    assert (r["min_ft"], r["max_ft"]) == pytest.approx((6.0, 8 / 12))


def test_elevation_feet_and_inches():
    r = p.elevation_ft("-6 ft 6 in.")
    assert (r["min_ft"], r["max_ft"]) == pytest.approx((-6.5, -6.5))
    r = p.elevation_ft("12 ft 3 in. below sea level")
    assert (r["min_ft"], r["max_ft"]) == pytest.approx((-12.25, -12.25))
    r = p.elevation_ft("6 ft 6 in.")
    assert (r["min_ft"], r["max_ft"]) == pytest.approx((6.5, 6.5))


def test_length_needs_unit_or_default():
    assert p.length_ft("12") is None
    assert p.length_ft("12", default_unit="m")["max_ft"] == pytest.approx(12 / 0.3048)
    assert p.length_ft(7.5, default_unit="ft")["min_ft"] == 7.5
    assert p.length_ft("not stated") is None


# --- USCS / SPT --------------------------------------------------------------

def test_uscs():
    assert p.uscs("SM") == ["SM"]
    assert p.uscs("SP-SM") == ["SP", "SM"]
    assert p.uscs("CL-ML") == ["CL", "ML"]
    assert p.uscs("(CH)") == ["CH"]
    assert p.uscs("sandy silt") == []
    assert p.uscs("SX") == []


@pytest.mark.parametrize("text,n,refusal", [
    ("N = 23", 23, False),
    ("23", 23, False),
    ("12 bpf", 12, False),
    ("4-6-9", 15, False),
    ("50/2\"", 50, True),
    ("WOH", 0, False),
    ("refusal", None, True),
])
def test_spt(text, n, refusal):
    r = p.spt_n(text)
    assert r["n"] == n and r["refusal"] is refusal


# --- strike and dip ----------------------------------------------------------

def test_strike_dip_quadrant():
    r = p.strike_dip("N45E, 30SE")
    assert (r["strike"], r["dip"], r["dip_direction"]) == (45, 30, "SE")
    r = p.strike_dip("N 30° W, 60° NE")
    assert (r["strike"], r["dip"], r["dip_direction"]) == (330, 60, "NE")


def test_strike_dip_azimuth_assumes_right_hand_rule():
    r = p.strike_dip("045/30")
    assert (r["strike"], r["dip"]) == (45, 30)
    assert r["convention_inferred"] is True


def test_strike_dip_rejects_garbage():
    assert p.strike_dip("steep") is None


# --- coordinates -------------------------------------------------------------
# Printed locations are parsed by model/coords.py (tests/test_coords.py); patterns keeps only
# the State Plane projection, used as an independent check there.

def test_lenient_coordinate_parse_is_gone():
    assert not hasattr(p, "coordinates")


def test_state_plane_projection_round_trip():
    e, n = p.sc_state_plane_forward(32.7765, -79.9311)
    back = p.sc_state_plane_inverse(e, n)
    assert back[0] == pytest.approx(32.7765, abs=1e-8) and back[1] == pytest.approx(-79.9311, abs=1e-8)
    assert 2.25e6 < e < 2.4e6 and 3.3e5 < n < 4.2e5  # Charleston: about 2.32M ft east, 0.37M ft north


# --- ages and names ----------------------------------------------------------

def test_age_ma_is_inferred():
    r = p.age_ma("late Pleistocene")
    assert r == {"younger_ma": 0.0117, "older_ma": 0.129, "inferred": True,
                 "source": "International Chronostratigraphic Chart v2023/09"}
    assert p.age_ma("unknown") is None


def test_unit_name_canonical():
    lex = Lexicon([{"name": "Wando", "status": "current", "replaced_by": None, "age": "late Pleistocene"}])
    r = p.unit_name("Wando Fm.", lex)
    assert r == {"canonical": "Wando", "in_geolex": True, "inferred": True}
    r = p.unit_name("Ten Mile Hill beds", lex)
    assert r["canonical"] == "ten mile hill" and r["in_geolex"] is False
    assert p.unit_name("undifferentiated sediments", lex) is None


# --- numbers and dates -------------------------------------------------------

def test_number():
    assert p.number("PI = 23") == 23.0
    assert p.number("LL 45%") == 45.0
    assert p.number("moisture 23.5 %") == 23.5
    assert p.number("NP") is None


def test_date():
    assert p.date("6/12/1985") == "1985-06-12"
    assert p.date("June 12, 1985") == "1985-06-12"
    assert p.date("1985-06-12") == "1985-06-12"
    assert p.date("Sept. 1985") == "1985-09"
    assert p.date("spring") is None


def test_length_unit_with_a_qualifier_is_read():
    # Reports often qualify the unit ("feet bls", "ft below land surface"); the unit still counts.
    assert p.length_ft(35, default_unit="feet bls")["max_ft"] == 35
    assert p.length_ft("12", default_unit="ft below land surface")["min_ft"] == 12
    assert p.length_ft(2, default_unit="m bgs")["max_ft"] == pytest.approx(2 / 0.3048)


def test_unknown_length_unit_is_not_normalized_instead_of_crashing():
    assert p.length_ft(3, default_unit="fathoms") is None
    assert p.length_ft("3", default_unit="furlongs") is None


# --- elevations and vertical datums --------------------------------------------

@pytest.mark.parametrize("text,unit,lo,hi", [
    ("-120 ft", None, -120.0, -120.0),
    ("−120 feet", None, -120.0, -120.0),                       # Unicode minus
    ("120 ft below sea level", None, -120.0, -120.0),
    ("about 120 feet below mean sea level", None, -120.0, -120.0),
    ("120 ft below NGVD 29", None, -120.0, -120.0),
    ("12 ft above sea level", None, 12.0, 12.0),
    ("-110 to -130 ft", None, -130.0, -110.0),
    ("-36.6 m", None, -36.6 / 0.3048, -36.6 / 0.3048),
    (-120, "ft", -120.0, -120.0),
    ("-120", "ft", -120.0, -120.0),
    ("12.5 ft (NAVD 88)", None, 12.5, 12.5),                   # the datum's year is not a value
])
def test_elevation_ft_keeps_the_sign(text, unit, lo, hi):
    r = p.elevation_ft(text, default_unit=unit)
    assert r["min_ft"] == pytest.approx(lo) and r["max_ft"] == pytest.approx(hi)


def test_elevation_ft_flags_approximate_and_refuses_depths():
    assert p.elevation_ft("about -120 ft")["approximate"] is True
    assert p.elevation_ft("120 ft below land surface") is None  # a depth, not an elevation
    assert p.elevation_ft("-120") is None                       # no unit
    assert p.elevation_ft("not legible") is None


def test_elevation_ft_matches_length_ft_for_plain_positive_values():
    for text in ("12 ft", "3.5 m", "10 to 15 ft"):
        assert p.elevation_ft(text) == p.length_ft(text)


@pytest.mark.parametrize("text,datum", [
    ("NGVD 29", "NGVD29"), ("National Geodetic Vertical Datum of 1929", "NGVD29"),
    ("sea-level datum of 1929", "NGVD29"), ("NAVD 88", "NAVD88"),
    ("North American Vertical Datum of 1988", "NAVD88"), ("mean sea level", "MSL"), ("msl", "MSL"),
    ("feet above sea level", "MSL"), ("below land surface", "land surface"), ("ft bls", "land surface"),
    ("ground surface", "land surface"), ("datum unknown", "unknown"), ("arbitrary datum", "unknown"),
    ("NGVD 29 and NAVD 88", None), ("the map sheet", None), (None, None),
])
def test_vertical_datum(text, datum):
    assert p.vertical_datum(text) == datum


@pytest.mark.parametrize("text,lo,hi", [
    ("from a high of 234 ft at SDS-5 to a low of 222 ft above sea level at SDS-17", 222.0, 234.0),
    ("4.07 ft above NAVD 88 at well 17MW-03S", 4.07, 4.07),
    ("-12 ft at well CHN-14", -12.0, -12.0),
])
def test_elevation_ft_ignores_numbers_inside_well_labels(text, lo, hi):
    r = p.elevation_ft(text)
    assert (r["min_ft"], r["max_ft"]) == pytest.approx((lo, hi))


@pytest.mark.parametrize("text,lo,hi", [
    ("minimum of –97 ft", -97.0, None),                              # a minimum stays a minimum
    ("minimum water level of 40 ft below sea level", -40.0, None),
    ("maximum of -12 ft", None, -12.0),
    ("max. 3 ft below sea level", None, -3.0),
    ("more than 40 ft below sea level", None, -40.0),               # deeper than -40
    ("as much as 120 ft below sea level", -120.0, None),             # down to -120
    ("as much as 30 ft above sea level", None, 30.0),
    ("at least 10 ft above sea level", 10.0, None),
    ("-62 ft", -62.0, -62.0),
])
def test_elevation_ft_keeps_bounds_with_the_sign(text, lo, hi):
    r = p.elevation_ft(text)
    assert r["min_ft"] == (pytest.approx(lo) if lo is not None else None)
    assert r["max_ft"] == (pytest.approx(hi) if hi is not None else None)
