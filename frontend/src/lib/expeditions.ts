export type ExpeditionId = "tara_oceans" | "tara_pacific" | "tara_coral";
export type SampleMedium = "seawater" | "plankton" | "coral" | "sediment" | "other";

type SourceVersion = {
  reference_url: string;
  version: string;
  filename: string;
  sha256: string;
  mapping_version: string;
  sample_count: number;
};

type CatalogSource = {
  expedition: ExpeditionId;
  status: "ready" | "pending";
  source: SourceVersion | null;
};

export type ExpeditionCatalog = {
  snapshot_id: string | null;
  sources: CatalogSource[];
};

export type ExpeditionQuery = {
  expeditions: ExpeditionId[];
  date_from?: string;
  date_to?: string;
  bbox?: { west: number; south: number; east: number; north: number };
  media?: SampleMedium[];
  depth_min_m?: number;
  depth_max_m?: number;
  snapshot_id?: string;
  offset?: number;
  limit?: number;
};

export type ExpeditionSample = {
  expedition: ExpeditionId;
  sample_id: string;
  station_id: string | null;
  date: string | null;
  latitude: number | null;
  longitude: number | null;
  depth_min_m: number | null;
  depth_max_m: number | null;
  depth_label: string | null;
  medium: SampleMedium | null;
  material_label: string | null;
};

export type ExpeditionResult = {
  snapshot_id: string;
  items: ExpeditionSample[];
  page: { offset: number; limit: number; total: number };
  summaries: (CatalogSource & {
    matched_samples: number | null;
    known_stations: number | null;
    date_from: string | null;
    date_to: string | null;
    excluded_missing: {
      total: number;
      coordinates: number;
      depth: number;
      medium: number;
      date: number;
    } | null;
  })[];
};
