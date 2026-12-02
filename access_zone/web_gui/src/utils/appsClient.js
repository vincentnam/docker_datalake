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

// Applications of the current project, and whether the user can create / start / stop them
export const listApplications = async () => {
  const response = await apiFetch("/apps", { method: "GET" });
  if (!response.ok) throw new Error(await readError(response));
  const data = await response.json();
  return {
    applications: Array.isArray(data.applications) ? data.applications : [],
    canManage: Boolean(data.can_manage),
  };
};

export const createApplication = async ({ name, image, port }) => {
  const response = await apiFetch("/apps", {
    method: "POST",
    body: JSON.stringify({ name, image, port }),
  });
  if (!response.ok) throw new Error(await readError(response));
  return response.json();
};

// replicas : 1 = start, 0 = stop (an app is never removed)
export const scaleApplication = async (name, replicas) => {
  const response = await apiFetch(`/apps/${encodeURIComponent(name)}/scale`, {
    method: "POST",
    body: JSON.stringify({ replicas }),
  });
  if (!response.ok) throw new Error(await readError(response));
  return response.json();
};
