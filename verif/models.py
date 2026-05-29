from __future__ import annotations

from typing import List, Set
from pydantic import BaseModel, Field, conint


class FIFOTransaction(BaseModel):
    cycle: conint(ge=0)
    syn_reset: conint(ge=0, le=1) = 0
    wr_en: conint(ge=0, le=1) = 0
    rd_en: conint(ge=0, le=1) = 0
    wr_data: conint(ge=0, le=65535) = 0


class FIFOStimulus(BaseModel):
    stimulus_id: str
    target_bins: Set[str] = Field(default_factory=set)
    transactions: List[FIFOTransaction] = Field(default_factory=list)

    def to_sv_stimulus_file(self) -> str:
        lines = ["cycle,syn_reset,wr_en,rd_en,wr_data_hex"]
        for t in self.transactions:
            lines.append(
                f"{t.cycle},{t.syn_reset},{t.wr_en},{t.rd_en},16'h{t.wr_data:04X}"
            )
        return "\n".join(lines) + "\n"


class FIFOResponse(BaseModel):
    cycle: int
    count: int
    empty: int
    full: int
    data_read: int = 0
    source: str = "model"