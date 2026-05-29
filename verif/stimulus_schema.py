from pydantic import BaseModel, Field, conint
from typing import List


class FIFOTransaction(BaseModel):
    cycle: conint(ge=0)
    syn_reset: conint(ge=0, le=1) = 0
    wr_en: conint(ge=0, le=1) = 0
    rd_en: conint(ge=0, le=1) = 0
    wr_data: conint(ge=0, le=65535) = 0


class FIFOStimulus(BaseModel):
    transactions: List[FIFOTransaction] = Field(min_length=50, max_length=50)


class FIFOResponse(BaseModel):
    cycle: int
    count: int
    empty: int
    full: int
    data_read: int = 0
    source: str = "model"