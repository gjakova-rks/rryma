"""Checks the ENTSO-E parser against hand-written documents in the platform's format.
Run: python tests/test_parser.py"""
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from update_data import parse_points, to_hourly  # noqa: E402

UTC = timezone.utc
NS = 'xmlns="urn:iec62325.351:tc57wg16:451-3:publicationdocument:7:3"'

FLOW_15M_A03 = f"""<?xml version="1.0" encoding="UTF-8"?>
<Publication_MarketDocument {NS}>
  <TimeSeries><curveType>A03</curveType>
    <Period><timeInterval><start>2026-12-05T23:00Z</start><end>2026-12-06T01:00Z</end></timeInterval>
      <resolution>PT15M</resolution>
      <Point><position>1</position><quantity>100</quantity></Point>
      <Point><position>3</position><quantity>200</quantity></Point>
      <Point><position>5</position><quantity>40</quantity></Point>
      <Point><position>6</position><quantity>60</quantity></Point>
    </Period>
  </TimeSeries>
</Publication_MarketDocument>"""

PRICE_BOTH = f"""<?xml version="1.0" encoding="UTF-8"?>
<Publication_MarketDocument {NS}>
  <TimeSeries><curveType>A01</curveType>
    <Period><timeInterval><start>2026-12-05T23:00Z</start><end>2026-12-06T01:00Z</end></timeInterval>
      <resolution>PT60M</resolution>
      <Point><position>1</position><price.amount>90.5</price.amount></Point>
      <Point><position>2</position><price.amount>80</price.amount></Point>
    </Period>
  </TimeSeries>
  <TimeSeries><curveType>A01</curveType>
    <Period><timeInterval><start>2026-12-05T23:00Z</start><end>2026-12-06T01:00Z</end></timeInterval>
      <resolution>PT15M</resolution>
      <Point><position>1</position><price.amount>1</price.amount></Point>
    </Period>
  </TimeSeries>
</Publication_MarketDocument>"""

GEN = f"""<?xml version="1.0" encoding="UTF-8"?>
<GL_MarketDocument xmlns="urn:iec62325.351:tc57wg16:451-6:generationloaddocument:3:0">
  <TimeSeries><inBiddingZone_Domain.mRID codingScheme="A01">10Y1001C--00100H</inBiddingZone_Domain.mRID><curveType>A01</curveType>
    <Period><timeInterval><start>2026-12-06T00:00Z</start><end>2026-12-06T01:00Z</end></timeInterval>
      <resolution>PT60M</resolution><Point><position>1</position><quantity>500</quantity></Point></Period></TimeSeries>
  <TimeSeries><inBiddingZone_Domain.mRID codingScheme="A01">10Y1001C--00100H</inBiddingZone_Domain.mRID><curveType>A01</curveType>
    <Period><timeInterval><start>2026-12-06T00:00Z</start><end>2026-12-06T01:00Z</end></timeInterval>
      <resolution>PT60M</resolution><Point><position>1</position><quantity>30</quantity></Point></Period></TimeSeries>
  <TimeSeries><outBiddingZone_Domain.mRID codingScheme="A01">10Y1001C--00100H</outBiddingZone_Domain.mRID><curveType>A01</curveType>
    <Period><timeInterval><start>2026-12-06T00:00Z</start><end>2026-12-06T01:00Z</end></timeInterval>
      <resolution>PT60M</resolution><Point><position>1</position><quantity>999</quantity></Point></Period></TimeSeries>
</GL_MarketDocument>"""

ACK = """<?xml version="1.0" encoding="UTF-8"?>
<Acknowledgement_MarketDocument xmlns="urn:iec62325.351:tc57wg16:451-1:acknowledgementdocument:7:0">
  <Reason><code>999</code><text>No matching data found</text></Reason></Acknowledgement_MarketDocument>"""

h0 = datetime(2026, 12, 5, 23, tzinfo=UTC)
h1 = datetime(2026, 12, 6, 0, tzinfo=UTC)

flow = to_hourly(parse_points(FLOW_15M_A03, "quantity"))
# hour 1: 100,100(carried),200,200(carried) -> 150 ; hour 2: 40,60,60,60 -> 55
assert flow == {h0: 150.0, h1: 55.0}, flow

price = to_hourly(parse_points(PRICE_BOTH, "price.amount"))
assert price == {h0: 90.5, h1: 80.0}, price  # hourly series wins, partial 15-min ignored

gen = to_hourly(parse_points(GEN, "quantity", combine="sum", skip_consumption=True))
assert gen == {h1: 530.0}, gen  # fuel types summed, consumption series skipped

assert parse_points(ACK, "quantity") == {}
assert parse_points(None, "quantity") == {}
print("parser tests passed")
