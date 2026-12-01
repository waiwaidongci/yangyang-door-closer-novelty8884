"""Input contract for 闭门器回位性能台架筛查."""
from pydantic import BaseModel, ConfigDict, Field


SLUG = 'yangyang-door-closer-novelty'
TITLE = '闭门器回位性能台架筛查'
METHOD = '单类支持向量机'
TEAM = '汐岬公共场馆设备交付组'
WORKFLOW = '从通过标定的闭门器台架记录学习回位时间、反弹角与到位力的组合边界，新到货批次由设备交付岗按边界挑选复验样品。'
DOWNSTREAM = '向收货工位交接参考边界、留出标定件通过率和待复验闭门器。'
RESOURCE = 'closer-bench'
SAMPLE_FILE = 'closer-spring-R9.csv'
MIN_ROWS = 35


PRIMARY_OUTPUT = 'novelty_margin'


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    closing_ms: float = Field(ge=100, le=18000)
    rebound_deg: float = Field(ge=0, le=25)
    latch_force_n: float = Field(ge=0, le=200)
    baseline: int = Field(ge=0, le=1)


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    nu: float = Field(0.1, ge=0.03, le=0.22)


def normalize(rows):
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Observation IDs must be unique within a batch.")
    return rows
