export async function api(path, { json, ...options } = {}) {
  if (json !== undefined) {
    options.body = JSON.stringify(json);
    options.headers = { "Content-Type": "application/json" };
  }
  const response = await fetch(`/api${path}`, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : response.statusText);
  return data;
}

export const STAGE_TITLES = {
  upload: "Upload",
  segregate: "Front / Close / Top segregation",
  superimpose: "Superimposition (GPS)",
  vlm: "VLM attributes → Excel",
  connect: "Pole connections",
};
export const STATUS_STYLE = {
  Pending: "bg-slate-500",
  Processing: "bg-sky-500 animate-pulse",
  "Awaiting Validation": "bg-amber-500",
  Approved: "bg-emerald-500",
  Rejected: "bg-rose-500",
  Failed: "bg-red-700",
};
export const imageUrl = (project, image, size, kind = "original") =>
  `/api/projects/${project.id}/image/${kind}/${image.id}?v=${encodeURIComponent(project.stages.superimpose.updated || "")}${
    size ? `&size=${size}` : ""}`;
export const hasOutput = (project, stage) => ["Awaiting Validation", "Approved", "Rejected"].includes(project.stages[stage].status);
export const megabytes = (n) => `${(n / 1048576).toFixed(1)} MB`;
export const PRIORITY = ["no_of_circuits", "no_of_insulators", "insulator_type", "cross_arm_type", "tree_encroachment", "cut_point", "end_point"];
