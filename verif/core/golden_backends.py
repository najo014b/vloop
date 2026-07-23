"""
Golden-model backends in any language.

The engine's golden model (input #2) is normally a Python object, but it can be
written in C, C++, SystemC, or anything else: compile it to an executable that
speaks a tiny line-oriented protocol, and wrap it with SubprocessGoldenModel.

Wire protocol (stdin -> stdout), chosen to be trivial in C/C++/SystemC:

    stdin:
        "<N> <M>\n"                 N transactions, M input columns
        "<name_1> ... <name_M>\n"   input field names (column order)
        N lines: "<v_1> ... <v_M>\n"   integer values per cycle (cycle = line idx)

    stdout:
        "<oname_1> ... <oname_K>\n" output field names (column order)
        N lines: "<o_1> ... <o_K>\n"   integer outputs per cycle

The model MUST reset its internal state at the start of each invocation (each
stimulus is independent) and emit exactly N output rows. See
examples/golden_models/ for a Python reference and an equivalent C reference.
"""
from __future__ import annotations

import subprocess
from typing import Dict, List, Optional, Sequence


class SubprocessGoldenModel:
    """GoldenModel backed by an external executable (C/C++/SystemC/...)."""

    def __init__(
        self,
        cmd: Sequence[str],
        input_fields: Sequence[str],
        output_fields: Sequence[str],
        cwd: Optional[str] = None,
        initial_response: Optional[Dict[str, int]] = None,
        persistent: bool = False,
        timeout: float = 120.0,
    ) -> None:
        self.cmd = list(cmd)
        self.input_fields = list(input_fields)
        self.output_fields = list(output_fields)
        self.cwd = cwd
        self._initial = initial_response
        self.persistent = persistent
        self.timeout = timeout
        self._proc: Optional[subprocess.Popen] = None

    # -- GoldenModel contract --------------------------------------------------

    def reset(self) -> None:
        # State resets per run() (each stimulus is independent), nothing to do.
        pass

    def initial_response(self) -> Dict[str, int]:
        if self._initial is not None:
            return dict(self._initial)
        return {f: 0 for f in self.output_fields}

    def run(self, transactions: List[Dict[str, int]]) -> List[Dict[str, int]]:
        payload = self._encode(transactions)
        raw = self._exchange(payload)
        return self._decode(raw, len(transactions))

    # -- protocol --------------------------------------------------------------

    def _encode(self, transactions: List[Dict[str, int]]) -> str:
        n, m = len(transactions), len(self.input_fields)
        lines = [f"{n} {m}", " ".join(self.input_fields)]
        for txn in transactions:
            lines.append(" ".join(str(int(txn.get(f, 0))) for f in self.input_fields))
        return "\n".join(lines) + "\n"

    def _decode(self, raw: str, n: int) -> List[Dict[str, int]]:
        lines = [ln for ln in raw.replace("\r", "").splitlines() if ln.strip() != ""]
        if not lines:
            raise RuntimeError(f"golden model produced no output (cmd={self.cmd})")
        header = lines[0].split()
        rows = lines[1:1 + n]
        if len(rows) < n:
            raise RuntimeError(f"golden model returned {len(rows)} rows, expected {n}")
        out: List[Dict[str, int]] = []
        for i, row in enumerate(rows):
            vals = row.split()
            resp = {name: int(v) for name, v in zip(header, vals)}
            resp["cycle"] = i
            resp["source"] = "model"
            out.append(resp)
        return out

    # -- transport -------------------------------------------------------------

    def _exchange(self, payload: str) -> str:
        if self.persistent:
            return self._exchange_persistent(payload)
        return self._exchange_oneshot(payload)

    def _exchange_oneshot(self, payload: str) -> str:
        proc = subprocess.run(
            self.cmd, input=payload, capture_output=True, text=True,
            cwd=self.cwd, timeout=self.timeout,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"golden model exited {proc.returncode}: {proc.stderr.strip()[:500]}")
        return proc.stdout

    def _exchange_persistent(self, payload: str) -> str:
        """
        Keep one long-running process and exchange one stimulus per round trip
        (avoids per-stimulus spawn cost). The model loops: read a block, reset,
        emit a block, flush. N is known to both sides so the reader knows how
        many output rows to consume.
        """

        if self._proc is None or self._proc.poll() is not None:
            self._proc = subprocess.Popen(
                self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, cwd=self.cwd, bufsize=1,
            )
        p = self._proc
        assert p.stdin and p.stdout
        n = int(payload.split(None, 1)[0])
        p.stdin.write(payload)
        p.stdin.flush()
        out_lines = []
        for _ in range(n + 1):  # 1 header line + N data lines
            line = p.stdout.readline()
            if line == "":
                raise RuntimeError("persistent golden model closed unexpectedly")
            out_lines.append(line)
        return "".join(out_lines)

    def close(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            try:
                self._proc.stdin.close()  # type: ignore[union-attr]
            except Exception:
                pass
            self._proc.terminate()
        self._proc = None
