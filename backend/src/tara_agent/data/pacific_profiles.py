"""Tara Pacific 微生物丰度缓存的公开范围与文件契约。"""

from enum import StrEnum

import polars as pl


class PacificHabitat(StrEnum):
    OPEN_OCEAN_WATER = "open_ocean_water"
    REEF_WATER = "reef_water"
    CORAL_SURROUNDING_WATER = "coral_surrounding_water"
    STONY_CORAL = "stony_coral"
    FIRE_CORAL = "fire_coral"
    BLUE_CORAL = "blue_coral"


PACIFIC_PROFILE_SCHEMAS = {
    "samples": {
        "sample_id": pl.String,
        "biosample": pl.String,
        "habitat": pl.String,
        "profile_available": pl.Boolean,
    },
    "units": {"motu_id": pl.String, "taxon_label": pl.String},
    "abundance": {"sample_id": pl.String, "motu_id": pl.String, "relative_abundance": pl.Float64},
}

PACIFIC_PROFILE_METHOD = "pacific-motu-profiles-v1"
