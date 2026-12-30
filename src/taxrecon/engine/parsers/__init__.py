"""Upload parsers for purchase registers and GSTR-2B JSON."""

from taxrecon.engine.parsers.gstr2b_json import parse_gstr2b
from taxrecon.engine.parsers.register import ParsedFile, parse_register
from taxrecon.engine.parsers.register_csv import parse_register_csv
from taxrecon.engine.parsers.register_xlsx import parse_register_xlsx

__all__ = [
    "ParsedFile",
    "parse_gstr2b",
    "parse_register",
    "parse_register_csv",
    "parse_register_xlsx",
]
