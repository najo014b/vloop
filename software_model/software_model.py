from __future__ import annotations

from collections import deque
from typing import List

from models import FIFOStimulus, FIFOResponse


class FIFOSoftwareModel:
    def __init__(self, depth: int = 8, width: int = 16) -> None:
        self.depth = depth
        self.width = width
        self.reset()

    def reset(self) -> None:
        self.mem = deque([], maxlen=self.depth)
        self.data_read = 0

    def step(self, syn_reset: int, wr_en: int, rd_en: int, wr_data: int, cycle: int) -> FIFOResponse:
        if syn_reset == 1:
            self.reset()
            return FIFOResponse(cycle=cycle, count=0, empty=1, full=0, data_read=0, source="model")

        do_write = wr_en == 1 and len(self.mem) < self.depth
        do_read = rd_en == 1 and len(self.mem) > 0

        if do_read:
            self.data_read = self.mem.popleft()

        if do_write:
            self.mem.append(wr_data & ((1 << self.width) - 1))

        count = len(self.mem)
        return FIFOResponse(
            cycle=cycle,
            count=count,
            empty=1 if count == 0 else 0,
            full=1 if count == self.depth else 0,
            data_read=self.data_read,
            source="model",
        )

    def run(self, stimulus: FIFOStimulus) -> List[FIFOResponse]:
        self.reset()
        responses = []
        for txn in stimulus.transactions:
            responses.append(
                self.step(
                    syn_reset=txn.syn_reset,
                    wr_en=txn.wr_en,
                    rd_en=txn.rd_en,
                    wr_data=txn.wr_data,
                    cycle=txn.cycle,
                )
            )
        return responses
