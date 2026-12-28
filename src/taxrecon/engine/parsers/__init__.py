"""Upload parsers for purchase registers and GSTR-2B JSON."""

from taxrecon.engine.parsers.gstr2b import parse_gstr2b
from taxrecon.engine.parsers.register import ParsedFile, parse_register

__all__ = ["ParsedFile", "parse_gstr2b", "parse_register"]
