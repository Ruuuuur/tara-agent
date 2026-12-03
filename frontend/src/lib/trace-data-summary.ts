import { resultCellValue } from "./result-cell-value";
import { translateUi, type Language } from "./i18n";

export type DataTag = { label: string; value: string; detail?: string };

// 标签仅概括已有条件；长名单保留完整提示，未记录的范围不推断为全量。
export function summarizeDataFilters(name: string, filters: Record<string, unknown>, language: Language = "zh"): DataTag[] {
  const t = (text: string, values: Array<string | number> = []) => translateUi(text, language, values);
  const separator = language === "en" ? ", " : "、";
  const record = (value: unknown): Record<string, unknown> => (
    value !== null && typeof value === "object" && !Array.isArray(value)
      ? value as Record<string, unknown> : {}
  );
  const selection = record(filters.selection);
  const query = { ...record(filters.context), ...filters, ...record(filters.query) };
  const tags: DataTag[] = [];
  const add = (label: string, value: unknown) => {
    if ((typeof value === "string" && value.trim()) || typeof value === "number") {
      tags.push({ label, value: String(value) });
    }
  };
  add("版本", query.dataset_version ?? query.snapshot_id);
  if (name === "query_expedition_samples") {
    const expeditions: Record<string, string> = {
      tara_oceans: "Tara Oceans", tara_pacific: "Tara Pacific", tara_coral: "Tara Coral",
    };
    const display = Array.isArray(query.expeditions)
      ? query.expeditions.map((value) => expeditions[String(value)] ?? String(value)).join(separator) : null;
    add("航次", display);
    if (typeof query.depth_min_m === "number") add("最浅深度（米）", query.depth_min_m);
    if (typeof query.depth_max_m === "number") add("最深深度（米）", query.depth_max_m);
  }
  if (name === "query_pacific_microbiome") {
    add("航次", "Tara Pacific");
    if (Array.isArray(query.habitats)) {
      add("生境", query.habitats.map((habitat) => resultCellValue("habitat", { habitat }, language)).join(separator));
    }
    if (Array.isArray(query.motu_ids)) add("mOTU 编号", query.motu_ids.join(separator));
    add("最浅深度（米）", query.depth_min_m);
    add("最深深度（米）", query.depth_max_m);
  }
  const taxon = query.taxon ?? selection.taxon;
  add("类群", taxon === "Bacillariophyta" ? t("硅藻") : taxon);
  if (taxon === "Bacillariophyta") tags[tags.length - 1].detail = "Bacillariophyta";
  add("信号层", query.assay === "MetaG" ? t("MetaG（DNA）") : query.assay === "MetaT" ? t("MetaT（RNA）") : query.assay);
  if (name === "compare_function_signals") add("比较", "MetaG ↔ MetaT");
  add("标记", query.marker);
  for (const [key, label] of [
    ["sample_name", "样本"], ["sample_id", "样本"], ["sample_id_pangaea", "样本"],
    ["pfam_accession", "目标 Pfam"], ["ocean_region_contains", "海区名称包含"],
    ["sample_name_contains", "样本名称包含"], ["environment_variable", "环境变量"],
  ]) add(label, query[key]);
  for (const [key, label] of [
    ["sample_names", "指定样本"], ["sample_ids", "指定样本"], ["sampling_keys", "采样编码"],
    ["pfam_accessions", "目标 Pfam"], ["gene_ids", "geneID"], ["depths", "水层"], ["size_fractions", "粒径组"],
  ]) {
    const value = query[key];
    if (Array.isArray(value) && value.length) {
      const items = value.map(String);
      tags.push({ label, value: items.length > 2 ? `${items.slice(0, 2).join(separator)} ${t("等 {0} 项", [items.length])}` : items.join(separator), detail: items.join(separator) });
    }
  }
  if (name === "function_atlas" && query.sample_names === null) add("范围", t("全部可用样本"));
  if (name === "compare_function_signals" && query.sampling_keys === null) add("范围", t("全部合格采样编码"));
  if (["function_atlas", "function_profile"].includes(name) && typeof query.top_n === "number") add("排名", `Top ${query.top_n} Pfam`);
  if (typeof query.max_i_evalue === "number") add("注释筛选", `i-Evalue ≤ ${query.max_i_evalue}`);
  if (typeof query.temperature_min === "number") add("温度", `≥ ${query.temperature_min} °C`);
  if (typeof query.temperature_max === "number") add("温度", `≤ ${query.temperature_max} °C`);
  if (typeof query.polar === "boolean") add("区域", query.polar ? t("极地") : t("非极地"));
  const groups: Record<string, string> = { station: "站位", polar: "极地/非极地", ocean_region: "海区", depth: "水层", size_fraction: "粒径组" };
  if (typeof query.group_by === "string") add("分组", groups[query.group_by] ? t(groups[query.group_by]) : query.group_by);
  for (const [key, label] of [["limit", "本页上限"], ["asv_limit", "分类单元上限"], ["sample_limit", "样本上限"], ["point_limit", "数据点上限"]]) {
    if (typeof query[key] === "number") add(label, t("{0} 条", [query[key] as number]));
  }
  return tags;
}

const datasetFiles: Record<string, string> = {
    context_general: "context_general.tsv", context_stat: "context_stat.tsv",
    tara_pacific_samples: "TARA-PACIFIC_samples-provenance_20220131d.tsv",
    "18s_v4": "TARA-Oceans_18S-V4_dada2_table.tsv",
    "18s_v9": "TARA-Oceans_18S-V9_dada2_table.tsv",
    matou_taxonomy: "MATOU-v1.5.taxonomy.tsv.gz", matou_pfam: "MATOU-v1.5.pfam.gz",
    matou_metag: "MATOU-v1.5.metaG.occurrences.gz", matou_metat: "MATOU-v1.5.metaT.occurrences.gz",
    matou_fasta: "MATOU-v1.5.fna.gz",
};

export function dataSourceLabel(name: string): string {
  return datasetFiles[name] ?? name;
}

const referenceFiles = new Set([
  "PfamA.list", "station_ocean.tsv", "physicochemistry.for.metaT.tsv",
  "station_Lat_Long_uniq.withTaraPrefix.tsv", "LHC.diatoms.MATOUv1.5.seqs.function.tsv.gz",
  "Bacillariophyta.MATOU-v1.5.Pfam.metaG.tsv.gz", "Bacillariophyta.MATOU-v1.5.Pfam.metaT.tsv.gz",
  "physicochemistry.tsv",
]);

// 先统一已知标识再去重；参考资料保留展示，未知来源不猜测所属类别。
export function sourceGroups(sources: string[]) {
  const filenames = [...new Set(sources.filter(Boolean).map(dataSourceLabel))];
  const originals = new Set(Object.values(datasetFiles));
  return [
    { label: "原始数据", files: filenames.filter((name) => originals.has(name)) },
    { label: "补充参考资料", files: filenames.filter((name) => referenceFiles.has(name)) },
    { label: "其他来源", files: filenames.filter((name) => !originals.has(name) && !referenceFiles.has(name)) },
  ].filter((group) => group.files.length > 0);
}
