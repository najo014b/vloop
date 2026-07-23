"""
RTL Parser - Extract port information from VHDL / Verilog / SystemVerilog RTL files.

Designed to generalise stimulus generation across *any* DUT:
  - balanced-paren extraction so port lists are never truncated by an internal ")"
  - VHDL generic / Verilog parameter resolution so vectored widths are correct
  - clear, typed errors instead of silently returning empty / wrong data

Public API:
    parse_rtl_file(path)      -> Dict[name, RTLPort]      (all ports of one file)
    parse_rtl_dir(rtl_dir)    -> (dut_name, Dict[name, RTLPort])
    extract_dut_ports(rtl_dir)-> Dict[name, RTLPort]      (input ports, no clock)
    get_dut_outputs(rtl_dir)  -> Dict[name, RTLPort]      (output ports)
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Literal, Optional, Tuple

# Substrings that mark a port as a clock or reset (matched case-insensitively).
CLOCK_HINTS = ("clk", "clock")
RESET_HINTS = ("reset", "rst")

_RTL_GLOBS = ("*.vhd", "*.vhdl", "*.v", "*.sv", "*.svh")


class RTLParseError(Exception):
    """Raised when an RTL file cannot be parsed into usable port information."""


@dataclass
class RTLPort:
    name: str
    direction: Literal["in", "out", "inout"]
    bit_width: int
    is_clock: bool = False
    is_reset: bool = False

    def __hash__(self):
        return hash((self.name, self.direction, self.bit_width))

    def __eq__(self, other):
        if not isinstance(other, RTLPort):
            return False
        return (self.name == other.name and
                self.direction == other.direction and
                self.bit_width == other.bit_width)


# --------------------------------------------------------------------------- #
# Shared helpers
# --------------------------------------------------------------------------- #

def _classify(port_name: str) -> Tuple[bool, bool]:
    """Return (is_clock, is_reset) for a port name."""
    low = port_name.lower()
    is_clock = any(h in low for h in CLOCK_HINTS)
    is_reset = any(h in low for h in RESET_HINTS)
    return is_clock, is_reset


def _eval_node(node: ast.AST) -> int:
    """Evaluate a restricted arithmetic AST node to an int."""
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, int):
            raise ValueError(f"non-integer constant: {node.value!r}")
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        val = _eval_node(node.operand)
        return +val if isinstance(node.op, ast.UAdd) else -val
    if isinstance(node, ast.BinOp):
        left, right = _eval_node(node.left), _eval_node(node.right)
        op = node.op
        if isinstance(op, ast.Add):
            return left + right
        if isinstance(op, ast.Sub):
            return left - right
        if isinstance(op, ast.Mult):
            return left * right
        if isinstance(op, (ast.Div, ast.FloorDiv)):
            return left // right
        if isinstance(op, ast.Mod):
            return left % right
        if isinstance(op, ast.Pow):
            return left ** right
    raise ValueError(f"unsupported expression element: {ast.dump(node)}")


def _safe_eval_int(expr: str, consts: Dict[str, int]) -> Optional[int]:
    """
    Evaluate a width / range expression to an int, substituting known
    generics/parameters. Returns None if it cannot be resolved.
    """
    expr = expr.strip()
    if not expr:
        return None

    # Substitute identifiers (longest first so f_WIDTH beats WIDTH).
    def _repl(m: re.Match) -> str:
        name = m.group(0)
        if name in consts:
            return str(consts[name])
        return name

    substituted = re.sub(r"[A-Za-z_]\w*", _repl, expr)

    # If any identifier survived substitution it is an unresolved symbol.
    if re.search(r"[A-Za-z_]", substituted):
        return None
    try:
        tree = ast.parse(substituted, mode="eval")
        return _eval_node(tree.body)
    except Exception:
        return None


def _extract_balanced(content: str, open_idx: int) -> Tuple[str, int]:
    """
    Given the index of an opening '(' in content, return (inner_text, idx_after_close)
    using depth counting so nested parens are handled correctly.
    """
    if content[open_idx] != "(":
        raise ValueError("expected '(' at open_idx")
    depth = 0
    for i in range(open_idx, len(content)):
        c = content[i]
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return content[open_idx + 1:i], i + 1
    raise RTLParseError("unbalanced parentheses while parsing port/generic block")


def _next_paren_block(content: str, start: int) -> Optional[Tuple[str, int]]:
    """Find the next '(' at/after start and balanced-extract it."""
    idx = content.find("(", start)
    if idx == -1:
        return None
    inner, end = _extract_balanced(content, idx)
    return inner, end


def _split_top_level(text: str, sep: str) -> List[str]:
    """Split text on sep, ignoring separators nested inside parentheses."""
    parts: List[str] = []
    depth = 0
    buf: List[str] = []
    for c in text:
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        if c == sep and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(c)
    if buf:
        parts.append("".join(buf))
    return [p.strip() for p in parts if p.strip()]


# --------------------------------------------------------------------------- #
# VHDL
# --------------------------------------------------------------------------- #

class VHDLParser:
    """Parse a VHDL entity declaration to extract port information."""

    @staticmethod
    def _strip_comments(content: str) -> str:
        # VHDL line comments start with '--'
        return re.sub(r"--[^\n]*", "", content)

    @staticmethod
    def parse_text(content: str) -> Tuple[str, Dict[str, RTLPort]]:
        content = VHDLParser._strip_comments(content)

        ent = re.search(r"\bentity\s+(\w+)\s+is\b", content, re.IGNORECASE)
        if not ent:
            raise RTLParseError("no VHDL 'entity' declaration found")
        entity_name = ent.group(1)

        # Scope the entity header to everything up to its 'end'.
        end = re.search(r"\bend\b", content[ent.end():], re.IGNORECASE)
        scope = content[ent.end(): ent.end() + (end.start() if end else len(content))]

        consts = VHDLParser._parse_generics(scope)
        ports = VHDLParser._parse_ports(scope, consts)
        if not ports:
            raise RTLParseError(f"entity '{entity_name}' has no parsable ports")
        return entity_name, ports

    @staticmethod
    def parse_file(vhdl_file: Path) -> Dict[str, RTLPort]:
        _, ports = VHDLParser.parse_text(vhdl_file.read_text(encoding="utf-8"))
        return ports

    @staticmethod
    def _parse_generics(scope: str) -> Dict[str, int]:
        consts: Dict[str, int] = {}
        m = re.search(r"\bgeneric\b", scope, re.IGNORECASE)
        if not m:
            return consts
        block = _next_paren_block(scope, m.end())
        if not block:
            return consts
        for decl in _split_top_level(block[0], ";"):
            # name[, name] : type [:= default]
            gm = re.match(
                r"(\w+(?:\s*,\s*\w+)*)\s*:\s*[^:=]+?(?::=\s*(.+))?$",
                decl,
                re.IGNORECASE | re.DOTALL,
            )
            if not gm or not gm.group(2):
                continue
            value = _safe_eval_int(gm.group(2), consts)
            if value is None:
                continue
            for name in (n.strip() for n in gm.group(1).split(",")):
                consts[name] = value
        return consts

    @staticmethod
    def _parse_ports(scope: str, consts: Dict[str, int]) -> Dict[str, RTLPort]:
        m = re.search(r"\bport\b", scope, re.IGNORECASE)
        if not m:
            raise RTLParseError("entity has no 'port (...)' block")
        block = _next_paren_block(scope, m.end())
        if not block:
            raise RTLParseError("entity 'port' keyword has no '(' block")

        ports: Dict[str, RTLPort] = {}
        for decl in _split_top_level(block[0], ";"):
            pm = re.match(
                r"(\w+(?:\s*,\s*\w+)*)\s*:\s*(in|out|inout)\b\s+(.+)$",
                decl,
                re.IGNORECASE | re.DOTALL,
            )
            if not pm:
                continue
            names = [n.strip() for n in pm.group(1).split(",")]
            direction = pm.group(2).lower()
            bit_width = VHDLParser._width_from_type(pm.group(3), consts, names)
            for name in names:
                is_clock, is_reset = _classify(name)
                ports[name] = RTLPort(name, direction, bit_width, is_clock, is_reset)
        return ports

    @staticmethod
    def _width_from_type(type_str: str, consts: Dict[str, int], names: List[str]) -> int:
        type_str = type_str.strip()
        # Vectored types: std_logic_vector(<hi> downto <lo>) / (<lo> to <hi>)
        rng = re.search(r"\((.*?)\b(downto|to)\b(.*?)\)", type_str, re.IGNORECASE | re.DOTALL)
        if rng:
            hi = _safe_eval_int(rng.group(1), consts)
            lo = _safe_eval_int(rng.group(3), consts)
            if hi is None or lo is None:
                raise RTLParseError(
                    f"could not resolve vector width for port(s) {names}: "
                    f"'{type_str.strip()}'. Define the generic's default value "
                    f"or pass it explicitly."
                )
            return abs(hi - lo) + 1
        # Scalar types -> 1 bit (std_logic, std_ulogic, bit, boolean, ...)
        return 1


# --------------------------------------------------------------------------- #
# Verilog / SystemVerilog
# --------------------------------------------------------------------------- #

class VerilogParser:
    """Parse a Verilog/SystemVerilog module header to extract port information."""

    @staticmethod
    def _strip_comments(content: str) -> str:
        content = re.sub(r"/\*.*?\*/", "", content, flags=re.DOTALL)  # block
        content = re.sub(r"//[^\n]*", "", content)                     # line
        return content

    @staticmethod
    def parse_text(content: str) -> Tuple[str, Dict[str, RTLPort]]:
        content = VerilogParser._strip_comments(content)

        mod = re.search(r"\bmodule\s+(\w+)", content)
        if not mod:
            raise RTLParseError("no Verilog 'module' declaration found")
        module_name = mod.group(1)

        consts = VerilogParser._parse_parameters(content)

        # After the module name: optional #(params) then (ports).
        pos = mod.end()
        hash_idx = content.find("#", pos)
        semi_idx = content.find(";", pos)
        if hash_idx != -1 and (semi_idx == -1 or hash_idx < semi_idx):
            pblock = _next_paren_block(content, hash_idx)
            if pblock:
                consts.update(VerilogParser._params_from_text(pblock[0], consts))
                pos = pblock[1]

        port_block = _next_paren_block(content, pos)
        if not port_block:
            raise RTLParseError(f"module '{module_name}' has no port list")

        ports = VerilogParser._parse_ansi_ports(port_block[0], consts)
        if not ports:
            # Non-ANSI: declarations live in the module body.
            ports = VerilogParser._parse_nonansi_ports(content[port_block[1]:], consts)
        if not ports:
            raise RTLParseError(f"module '{module_name}' has no parsable ports")
        return module_name, ports

    @staticmethod
    def parse_file(verilog_file: Path) -> Dict[str, RTLPort]:
        _, ports = VerilogParser.parse_text(verilog_file.read_text(encoding="utf-8"))
        return ports

    @staticmethod
    def _params_from_text(text: str, consts: Dict[str, int]) -> Dict[str, int]:
        found: Dict[str, int] = {}
        for m in re.finditer(r"\bparameter\b[^=;]*?(\w+)\s*=\s*([^,;)]+)", text, re.IGNORECASE):
            val = _safe_eval_int(m.group(2), {**consts, **found})
            if val is not None:
                found[m.group(1)] = val
        return found

    @staticmethod
    def _parse_parameters(content: str) -> Dict[str, int]:
        return VerilogParser._params_from_text(content, {})

    @staticmethod
    def _width_from_range(range_text: Optional[str], consts: Dict[str, int],
                          names: List[str]) -> int:
        if not range_text:
            return 1
        m = re.match(r"\s*(.+?)\s*:\s*(.+?)\s*$", range_text)
        if not m:
            return 1
        hi = _safe_eval_int(m.group(1), consts)
        lo = _safe_eval_int(m.group(2), consts)
        if hi is None or lo is None:
            raise RTLParseError(
                f"could not resolve vector width for port(s) {names}: "
                f"'[{range_text}]'. Define the parameter's value."
            )
        return abs(hi - lo) + 1

    @staticmethod
    def _parse_ansi_ports(port_text: str, consts: Dict[str, int]) -> Dict[str, RTLPort]:
        ports: Dict[str, RTLPort] = {}
        last_dir: Optional[str] = None
        last_width = 1
        for item in _split_top_level(port_text, ","):
            dm = re.match(
                r"(input|output|inout)\b\s*(?:wire|reg|logic|signed|unsigned|\s)*"
                r"(?:\[([^\]]+)\])?\s*(\w+)\s*$",
                item,
                re.IGNORECASE,
            )
            if dm:
                last_dir = {"input": "in", "output": "out", "inout": "inout"}[dm.group(1).lower()]
                last_width = VerilogParser._width_from_range(dm.group(2), consts, [dm.group(3)])
                name = dm.group(3)
            else:
                # Continuation: bare name inheriting previous direction (input a, b, c).
                cm = re.match(r"(?:\[([^\]]+)\])?\s*(\w+)\s*$", item)
                if not cm or last_dir is None:
                    continue
                if cm.group(1):
                    last_width = VerilogParser._width_from_range(cm.group(1), consts, [cm.group(2)])
                name = cm.group(2)
            is_clock, is_reset = _classify(name)
            ports[name] = RTLPort(name, last_dir, last_width, is_clock, is_reset)
        return ports

    @staticmethod
    def _parse_nonansi_ports(body: str, consts: Dict[str, int]) -> Dict[str, RTLPort]:
        ports: Dict[str, RTLPort] = {}
        for m in re.finditer(
            r"\b(input|output|inout)\b\s*(?:wire|reg|logic|signed|unsigned|\s)*"
            r"(?:\[([^\]]+)\])?\s*([\w\s,]+?);",
            body,
            re.IGNORECASE,
        ):
            direction = {"input": "in", "output": "out", "inout": "inout"}[m.group(1).lower()]
            names = [n.strip() for n in m.group(3).split(",") if n.strip()]
            width = VerilogParser._width_from_range(m.group(2), consts, names)
            for name in names:
                is_clock, is_reset = _classify(name)
                ports[name] = RTLPort(name, direction, width, is_clock, is_reset)
        return ports


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #

def parse_rtl_file(rtl_file: Path) -> Dict[str, RTLPort]:
    """Auto-detect RTL file type and parse it into {port_name: RTLPort}."""
    rtl_file = Path(rtl_file)
    if not rtl_file.exists():
        raise FileNotFoundError(f"RTL file not found: {rtl_file}")
    suffix = rtl_file.suffix.lower()
    try:
        if suffix in (".vhd", ".vhdl"):
            return VHDLParser.parse_file(rtl_file)
        if suffix in (".v", ".sv", ".svh"):
            return VerilogParser.parse_file(rtl_file)
    except RTLParseError as e:
        raise RTLParseError(f"{rtl_file.name}: {e}") from e
    raise ValueError(f"Unsupported RTL file type: {suffix!r} ({rtl_file.name})")


def _find_rtl_files(rtl_dir: Path) -> List[Path]:
    rtl_dir = Path(rtl_dir)
    if not rtl_dir.exists():
        raise FileNotFoundError(f"RTL directory not found: {rtl_dir}")
    if not rtl_dir.is_dir():
        raise NotADirectoryError(f"RTL path is not a directory: {rtl_dir}")
    files: List[Path] = []
    for pattern in _RTL_GLOBS:
        files.extend(rtl_dir.glob(pattern))
    if not files:
        raise FileNotFoundError(
            f"No RTL files ({', '.join(_RTL_GLOBS)}) found in {rtl_dir}"
        )
    return files


def parse_rtl_dir(rtl_dir: Path) -> Tuple[str, Dict[str, RTLPort]]:
    """
    Find the top RTL file in rtl_dir (largest by size) and parse it once.
    Returns (dut_name, all_ports). Tries each file until one parses.
    """
    files = sorted(_find_rtl_files(rtl_dir), key=lambda f: f.stat().st_size, reverse=True)
    errors: List[str] = []
    for rtl_file in files:
        try:
            ports = parse_rtl_file(rtl_file)
            if ports:
                return rtl_file.stem, ports
        except (RTLParseError, ValueError) as e:
            errors.append(str(e))
    raise RTLParseError(
        "Could not parse any RTL file in "
        f"{rtl_dir}:\n  - " + "\n  - ".join(errors)
    )


def extract_dut_ports(rtl_dir: Path) -> Dict[str, RTLPort]:
    """Input ports usable as stimuli: direction 'in', excluding the clock."""
    _, all_ports = parse_rtl_dir(rtl_dir)
    inputs = {
        name: port for name, port in all_ports.items()
        if port.direction == "in" and not port.is_clock
    }
    if not inputs:
        raise RTLParseError(
            f"No drivable input ports found in {rtl_dir} "
            "(every input was classified as a clock?)."
        )
    return inputs


def get_dut_outputs(rtl_dir: Path) -> Dict[str, RTLPort]:
    """Output ports of the DUT (direction 'out')."""
    _, all_ports = parse_rtl_dir(rtl_dir)
    return {
        name: port for name, port in all_ports.items()
        if port.direction == "out"
    }


if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1:
        target = Path(sys.argv[1])
        port_map = (parse_rtl_file(target) if target.is_file()
                    else parse_rtl_dir(target)[1])
        for nm, p in sorted(port_map.items()):
            tag = "clk" if p.is_clock else ("rst" if p.is_reset else "")
            print(f"{nm:18} : {p.direction:5} [{p.bit_width:3}] {tag}")
    else:
        print("usage: python rtl_parser.py <rtl_file_or_dir>")
