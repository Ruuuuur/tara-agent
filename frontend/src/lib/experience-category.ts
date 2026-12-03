export type ExperienceCategory = "active" | "draft" | "disabled";
export function experienceCategory(status: string): ExperienceCategory | undefined {
  if (status === "active" || status === "draft") return status;
  // 兼容早期“不采用”记录，统一归入已停用。
  if (status === "disabled" || status === "rejected") return "disabled";
  return undefined;
}
