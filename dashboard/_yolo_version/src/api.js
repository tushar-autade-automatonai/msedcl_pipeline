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
  upload: "Upload raw data",
  preprocess: "Preprocessing",
  detect: "YOLO detection",
  superimpose: "Superimposed validation",
  segregate: "Segregation",
  gps: "SRT / GPS matching",
};
export const LATER = ["Pole connectivity", "Attribute extraction", "Final validation", "Export"];
export const STATUS_STYLE = {
  Pending: "bg-slate-500",
  Processing: "bg-sky-500 animate-pulse",
  "Awaiting Validation": "bg-amber-500",
  Approved: "bg-emerald-500",
  Rejected: "bg-rose-500",
  Failed: "bg-red-700",
};
export const imageUrl = (project, kind, image, size) =>
  `/api/projects/${project.id}/image/${kind}/${image.id}?v=${encodeURIComponent(
    project.stages[kind === "superimposed" ? "superimpose" : "preprocess"].updated || "",
  )}${size ? `&size=${size}` : ""}`;
export const megabytes = (n) => `${(n / 1048576).toFixed(1)} MB`;
