import { apiFetch } from "./apiClient";

// Message of the API ({"error": ...}), else the HTTP status
const readError = async (response) => {
  try {
    const data = await response.json();
    return data.error || `HTTP ${response.status}`;
  } catch (e) {
    return `HTTP ${response.status}`;
  }
};

// Applications of the current project, its environment (null when the project has not the service apps),
// the end of the host of its public apps, and whether the user can create / start / stop them
export const listApplications = async () => {
  const response = await apiFetch("/apps", { method: "GET" });
  if (!response.ok) throw new Error(await readError(response));
  const data = await response.json();
  return {
    applications: Array.isArray(data.applications) ? data.applications : [],
    environment: data.environment || null,
    hostSuffix: data.host_suffix || null,
    canManage: Boolean(data.can_manage),
  };
};

// internal : no public address, only the apps of the environment reach it at <name>:<port> (database...), its
// notebooks and Airflow tasks at cluster_address (<name>.<namespace>.svc.cluster.local:<port>)
// volume : {path, size in Gi} or null
// variables : [{name, value}], written in a Secret of the app, never shown again
export const createApplication = async ({ name, image, port, internal, volume, variables }) => {
  const response = await apiFetch("/apps", {
    method: "POST",
    body: JSON.stringify({ name, image, port, internal, volume, variables }),
  });
  if (!response.ok) throw new Error(await readError(response));
  return response.json();
};

// replicas : 1 = start, 0 = stop
export const scaleApplication = async (name, replicas) => {
  const response = await apiFetch(`/apps/${encodeURIComponent(name)}/scale`, {
    method: "POST",
    body: JSON.stringify({ replicas }),
  });
  if (!response.ok) throw new Error(await readError(response));
  return response.json();
};

// Remove an app (its creator or an admin of the project). deleteVolume : also its volume, else kept for an app
// created again with the same name. Answer : {name, volume : "deleted" | "kept" | null}
export const deleteApplication = async (name, deleteVolume) => {
  const query = deleteVolume ? "?delete_volume=true" : "";
  const response = await apiFetch(`/apps/${encodeURIComponent(name)}${query}`, { method: "DELETE" });
  if (!response.ok) throw new Error(await readError(response));
  return response.json();
};
