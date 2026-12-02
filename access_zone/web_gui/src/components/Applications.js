// src/components/Applications.js
// Applications of the current project : one container per app in Kubernetes, served at /apps/<project>-<name>/
import React, { useCallback, useEffect, useState } from "react";
import { Toast } from "primereact/toast";
import { ExternalLink, Globe, Play, RefreshCw, Rocket, Square } from "lucide-react";
import useToast from "../hooks/useToast";
import { getActiveProject } from "../utils/authUtils";
import { createApplication, listApplications, scaleApplication } from "../utils/appsClient";

const STATUS_STYLES = {
  running: "border-green-100 bg-green-50 text-green-700",
  starting: "border-amber-100 bg-amber-50 text-amber-700",
  stopped: "border-gray-200 bg-gray-50 text-gray-500",
  error: "border-red-100 bg-red-50 text-red-600",
};

const STATUS_LABELS = {
  running: "En ligne",
  starting: "Démarrage",
  stopped: "Arrêtée",
  error: "Erreur",
};

// Same rule as the API : <project>-<name>, the project name in lowercase with "-" instead of the other characters
const buildApplicationName = (projectName, name) =>
  `${(projectName || "").toLowerCase().replace(/[^a-z0-9-]+/g, "-").replace(/^-+|-+$/g, "")}-${name}`;

const Applications = () => {
  const [toast, showError, showSuccess] = useToast();
  const [projectName, setProjectName] = useState(getActiveProject());
  const [applications, setApplications] = useState([]);
  const [canManage, setCanManage] = useState(false);
  const [loading, setLoading] = useState(false);
  const [creating, setCreating] = useState(false);
  const [form, setForm] = useState({ name: "", image: "", port: "8501" });

  // showLoading false : silent refresh (status of the apps that start)
  const loadApplications = useCallback(async (showLoading = true) => {
    setProjectName(getActiveProject());
    if (showLoading) setLoading(true);
    try {
      const data = await listApplications();
      setApplications(data.applications);
      setCanManage(data.canManage);
    } catch (error) {
      showError("Applications", error.message);
    } finally {
      if (showLoading) setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    loadApplications();
    const reload = () => loadApplications();
    window.addEventListener("projectChanged", reload);
    return () => window.removeEventListener("projectChanged", reload);
  }, [loadApplications]);

  // While an app starts, its status is read again every 5 s
  useEffect(() => {
    if (!applications.some((application) => application.status === "starting")) return undefined;
    const timer = setInterval(() => loadApplications(false), 5000);
    return () => clearInterval(timer);
  }, [applications, loadApplications]);

  const handleCreate = async (event) => {
    event.preventDefault();
    setCreating(true);
    try {
      const created = await createApplication({
        name: form.name.trim(),
        image: form.image.trim(),
        port: Number(form.port),
      });
      showSuccess("Application créée", created.url);
      setForm((previous) => ({ ...previous, name: "", image: "" }));
      await loadApplications(false);
    } catch (error) {
      showError("Création impossible", error.message);
    } finally {
      setCreating(false);
    }
  };

  const handleScale = async (application, replicas) => {
    try {
      await scaleApplication(application.name, replicas);
      showSuccess(replicas ? "Application relancée" : "Application arrêtée", application.name);
      await loadApplications(false);
    } catch (error) {
      showError("Action impossible", error.message);
    }
  };

  const previewName = form.name.trim() ? buildApplicationName(projectName, form.name.trim()) : null;

  return (
    <div className="min-h-screen bg-[#F8F9FB] pb-20">
      <Toast ref={toast} />

      <div className="bg-white border-b border-gray-200 px-8 py-10 mb-8 shadow-sm">
        <div className="max-w-7xl mx-auto">
          <div className="flex items-center gap-2 mb-2">
            <Globe size={18} className="text-purple-600" />
            <span className="text-[10px] font-black uppercase tracking-[0.2em] text-purple-600">
              Applications Web
            </span>
          </div>
          <h1 className="text-4xl font-black text-gray-900 tracking-tighter uppercase italic">
            Projet : <span className="text-purple-600">{projectName}</span>
          </h1>
        </div>
      </div>

      <div className="max-w-6xl mx-auto px-6 space-y-10">
        {/* 1. DEPLOY FORM */}
        <section className="rounded-[2rem] border border-gray-100 bg-white p-6 md:p-8 shadow-xl shadow-gray-200/40">
          <div className="flex items-center gap-3 mb-4">
            <div className="p-2 bg-purple-50 rounded-lg">
              <Rocket className="w-5 h-5 text-purple-600" />
            </div>
            <h2 className="text-xl font-bold text-gray-800 tracking-tight">Déployer une application</h2>
          </div>

          {canManage ? (
            <form onSubmit={handleCreate} className="grid grid-cols-1 gap-3 md:grid-cols-[1fr_2fr_120px_auto]">
              <input
                type="text"
                placeholder="Nom (ex : dashboard)"
                value={form.name}
                onChange={(e) => setForm({ ...form, name: e.target.value })}
                className="h-11 rounded-xl border border-gray-200 bg-white px-4 text-sm font-medium text-gray-700 outline-none ring-purple-200 transition focus:ring-2"
              />
              <input
                type="text"
                placeholder="Image (ex : docker.io/utilisateur/app:1.0)"
                value={form.image}
                onChange={(e) => setForm({ ...form, image: e.target.value })}
                className="h-11 rounded-xl border border-gray-200 bg-white px-4 text-sm font-medium text-gray-700 outline-none ring-purple-200 transition focus:ring-2"
              />
              <input
                type="number"
                min="1"
                max="65535"
                placeholder="Port"
                value={form.port}
                onChange={(e) => setForm({ ...form, port: e.target.value })}
                className="h-11 rounded-xl border border-gray-200 bg-white px-4 text-sm font-medium text-gray-700 outline-none ring-purple-200 transition focus:ring-2"
              />
              <button
                type="submit"
                disabled={creating || !form.name.trim() || !form.image.trim() || !form.port}
                className="inline-flex h-11 items-center justify-center gap-2 rounded-xl bg-purple-700 px-5 text-sm font-semibold text-white transition hover:bg-purple-800 disabled:cursor-not-allowed disabled:opacity-50"
              >
                <Rocket size={15} />
                Déployer
              </button>
            </form>
          ) : (
            <p className="text-sm text-gray-500">
              Le rôle admin, bucket_owner ou bucket_admin dans ce projet est nécessaire pour déployer une application.
            </p>
          )}

          {canManage && previewName && (
            <p className="mt-3 text-xs font-medium text-gray-500">
              Adresse : <span className="font-mono text-gray-700">/apps/{previewName}/</span>
            </p>
          )}

          <div className="mt-5 rounded-xl border border-gray-100 bg-gray-50 p-4 text-xs leading-relaxed text-gray-500">
            L'image doit être sur un registre public, tourner sans root (elle est lancée avec l'UID 1000), écouter
            sur le port indiqué et servir ses pages sous le préfixe donné dans la variable{" "}
            <span className="font-mono text-gray-700">DATALAKE_APP_PATH</span>. Exemple pour Streamlit :{" "}
            <span className="font-mono text-gray-700">
              streamlit run app.py --server.port $DATALAKE_APP_PORT --server.baseUrlPath $DATALAKE_APP_PATH
            </span>
            . L'application n'a accès qu'à internet : ni au stockage du lac, ni aux autres services.
          </div>
        </section>

        {/* 2. APPLICATIONS OF THE PROJECT */}
        <section className="rounded-[2rem] border border-gray-100 bg-white shadow-xl shadow-gray-200/40 overflow-hidden">
          <div className="flex items-center justify-between p-6">
            <h2 className="text-xl font-bold text-gray-800 tracking-tight">Applications du projet</h2>
            <button
              onClick={() => loadApplications()}
              disabled={loading}
              className="inline-flex items-center gap-2 rounded-xl border border-gray-200 px-3 py-2 text-xs font-semibold text-gray-600 transition hover:border-purple-200 hover:text-purple-700 disabled:opacity-50"
            >
              <RefreshCw size={14} className={loading ? "animate-spin" : ""} />
              Actualiser
            </button>
          </div>

          <div className="divide-y divide-gray-100 border-t border-gray-100">
            {applications.map((application) => (
              <div key={application.name} className="flex flex-col gap-3 px-6 py-4 md:flex-row md:items-center md:justify-between">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    {application.status === "running" ? (
                      <a
                        href={application.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-center gap-1 font-bold text-purple-700 underline hover:text-purple-900"
                      >
                        {application.name}
                        <ExternalLink size={13} />
                      </a>
                    ) : (
                      <span className="font-bold text-gray-700">{application.name}</span>
                    )}
                    <span
                      className={`rounded-md border px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide ${
                        STATUS_STYLES[application.status] || STATUS_STYLES.stopped
                      }`}
                    >
                      {STATUS_LABELS[application.status] || application.status}
                    </span>
                  </div>
                  <p className="mt-1 break-all text-xs text-gray-400">
                    {application.image} · port {application.port}
                    {application.owner ? ` · ${application.owner}` : ""}
                    {application.created_at ? ` · ${new Date(application.created_at).toLocaleDateString()}` : ""}
                  </p>
                  {application.message && (
                    <p className="mt-1 break-all text-xs font-medium text-red-600">{application.message}</p>
                  )}
                </div>

                {canManage && (
                  <div className="shrink-0">
                    {application.replicas > 0 ? (
                      <button
                        onClick={() => handleScale(application, 0)}
                        className="inline-flex items-center gap-1 rounded-lg border border-red-100 bg-red-50 px-3 py-1.5 text-xs font-semibold text-red-600 transition hover:bg-red-100"
                      >
                        <Square size={13} />
                        Arrêter
                      </button>
                    ) : (
                      <button
                        onClick={() => handleScale(application, 1)}
                        className="inline-flex items-center gap-1 rounded-lg border border-green-100 bg-green-50 px-3 py-1.5 text-xs font-semibold text-green-700 transition hover:bg-green-100"
                      >
                        <Play size={13} />
                        Relancer
                      </button>
                    )}
                  </div>
                )}
              </div>
            ))}
            {!applications.length && (
              <p className="px-6 py-8 text-center text-sm text-gray-400">
                {loading ? "Chargement..." : "Aucune application dans ce projet."}
              </p>
            )}
          </div>
        </section>
      </div>
    </div>
  );
};

export default Applications;
