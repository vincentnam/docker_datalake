// src/components/Applications.js
// Applications of the current environment : one container per app in Kubernetes, in the namespace of the environment.
// Public app : served on its own domain <app>.<environment>.<domain of the apps>.
// Internal app (database...) : no address, the apps of the environment reach it at <app>:<port>.
import React, { useCallback, useEffect, useState } from "react";
import { Toast } from "primereact/toast";
import { Database, ExternalLink, Globe, HardDrive, Lock, Play, Plus, RefreshCw, Rocket, Square, Trash2, X } from "lucide-react";
import useToast from "../hooks/useToast";
import { getActiveProject } from "../utils/authUtils";
import { createApplication, deleteApplication, listApplications, scaleApplication } from "../utils/appsClient";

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

const INPUT_CLASS =
  "h-11 rounded-xl border border-gray-200 bg-white px-4 text-sm font-medium text-gray-700 outline-none ring-purple-200 transition focus:ring-2";

// 24 random characters, letters and digits only (no character to escape in a connection URL)
const randomPassword = () => {
  const alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789";
  const values = new Uint32Array(24);
  window.crypto.getRandomValues(values);
  return Array.from(values, (value) => alphabet[value % alphabet.length]).join("");
};

// Official images that run without root (UID 1000) when their data is in the volume
const PRESETS = {
  web: {
    label: "Application web",
    build: () => ({ name: "", image: "", port: "8501", internal: false, volumePath: "", volumeSize: "1", variables: [] }),
  },
  postgres: {
    label: "PostgreSQL",
    // Data in a sub-folder of the volume : PostgreSQL wants a data folder that belongs to its user
    build: () => ({
      name: "postgres",
      image: "docker.io/library/postgres:17",
      port: "5432",
      internal: true,
      volumePath: "/var/lib/postgresql/data",
      volumeSize: "5",
      variables: [
        { name: "POSTGRES_USER", value: "app" },
        { name: "POSTGRES_PASSWORD", value: randomPassword() },
        { name: "POSTGRES_DB", value: "app" },
        { name: "PGDATA", value: "/var/lib/postgresql/data/pgdata" },
      ],
    }),
  },
  mariadb: {
    label: "MariaDB",
    build: () => ({
      name: "mariadb",
      image: "docker.io/library/mariadb:11",
      port: "3306",
      internal: true,
      volumePath: "/var/lib/mysql",
      volumeSize: "5",
      variables: [
        { name: "MARIADB_ROOT_PASSWORD", value: randomPassword() },
        { name: "MARIADB_DATABASE", value: "app" },
        { name: "MARIADB_USER", value: "app" },
        { name: "MARIADB_PASSWORD", value: randomPassword() },
      ],
    }),
  },
  mongo: {
    label: "MongoDB",
    build: () => ({
      name: "mongo",
      image: "docker.io/library/mongo:8",
      port: "27017",
      internal: true,
      volumePath: "/data/db",
      volumeSize: "5",
      variables: [
        { name: "MONGO_INITDB_ROOT_USERNAME", value: "app" },
        { name: "MONGO_INITDB_ROOT_PASSWORD", value: randomPassword() },
      ],
    }),
  },
};

const Applications = () => {
  const [toast, showError, showSuccess] = useToast();
  const [projectName, setProjectName] = useState(getActiveProject());
  const [applications, setApplications] = useState([]);
  const [environment, setEnvironment] = useState(null);
  const [hostSuffix, setHostSuffix] = useState(null);
  const [canManage, setCanManage] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [loading, setLoading] = useState(false);
  const [creating, setCreating] = useState(false);
  const [preset, setPreset] = useState("web");
  const [form, setForm] = useState(PRESETS.web.build());
  // App being removed : {name, typedName, deleteVolume}, null when no removal is asked
  const [removal, setRemoval] = useState(null);
  const [removing, setRemoving] = useState(false);

  // showLoading false : silent refresh (status of the apps that start)
  const loadApplications = useCallback(async (showLoading = true) => {
    setProjectName(getActiveProject());
    if (showLoading) setLoading(true);
    try {
      const data = await listApplications();
      setApplications(data.applications);
      setEnvironment(data.environment);
      setHostSuffix(data.hostSuffix);
      setCanManage(data.canManage);
      setLoaded(true);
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

  const choosePreset = (key) => {
    setPreset(key);
    setForm(PRESETS[key].build());
  };

  const setVariable = (index, field, value) => {
    setForm((previous) => ({
      ...previous,
      variables: previous.variables.map((variable, i) => (i === index ? { ...variable, [field]: value } : variable)),
    }));
  };

  const addVariable = () => {
    setForm((previous) => ({ ...previous, variables: [...previous.variables, { name: "", value: "" }] }));
  };

  const removeVariable = (index) => {
    setForm((previous) => ({ ...previous, variables: previous.variables.filter((_, i) => i !== index) }));
  };

  const handleCreate = async (event) => {
    event.preventDefault();
    setCreating(true);
    try {
      const volumePath = form.volumePath.trim();
      const created = await createApplication({
        name: form.name.trim(),
        image: form.image.trim(),
        port: Number(form.port),
        internal: form.internal,
        volume: volumePath ? { path: volumePath, size: Number(form.volumeSize) } : null,
        variables: form.variables
          .map((variable) => ({ name: variable.name.trim(), value: variable.value }))
          .filter((variable) => variable.name),
      });
      showSuccess("Application créée", created.url || `Adresse interne : ${created.internal_address}`);
      setForm(PRESETS[preset].build());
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

  const handleDelete = async () => {
    if (!removal) return;
    setRemoving(true);
    try {
      const result = await deleteApplication(removal.name, removal.deleteVolume);
      const volumeMessage =
        result.volume === "kept"
          ? " (volume gardé : une application recréée avec le même nom retrouve ses données)"
          : result.volume === "deleted"
            ? " (volume supprimé)"
            : "";
      showSuccess("Application supprimée", `${removal.name}${volumeMessage}`);
      setRemoval(null);
      await loadApplications(false);
    } catch (error) {
      showError("Suppression impossible", error.message);
    } finally {
      setRemoving(false);
    }
  };

  const name = form.name.trim();
  const previewAddress = !name
    ? null
    : form.internal
      ? `${name}:${form.port} (depuis les applications de l'environnement)`
      : hostSuffix
        ? `${name}.${hostSuffix}`
        : null;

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

          {loaded && !environment && (
            <p className="text-sm text-gray-500">
              Ce projet n'a pas le service applications : l'administrateur l'ajoute avec le rôle client{" "}
              <span className="font-mono text-gray-700">apps</span> du groupe dans Keycloak, ou le tag{" "}
              <span className="font-mono text-gray-700">apps</span> du projet dans Keystone.
            </p>
          )}

          {loaded && environment && !canManage && (
            <p className="text-sm text-gray-500">
              Le rôle reader ne permet pas de déployer une application : un autre rôle dans ce projet est nécessaire.
            </p>
          )}

          {canManage && (
            <form onSubmit={handleCreate} className="space-y-4">
              <div className="flex flex-wrap gap-2">
                {Object.entries(PRESETS).map(([key, value]) => (
                  <button
                    key={key}
                    type="button"
                    onClick={() => choosePreset(key)}
                    className={`inline-flex items-center gap-1 rounded-lg border px-3 py-1.5 text-xs font-semibold transition ${
                      preset === key
                        ? "border-purple-300 bg-purple-50 text-purple-700"
                        : "border-gray-200 text-gray-600 hover:border-purple-200 hover:text-purple-700"
                    }`}
                  >
                    {key === "web" ? <Globe size={13} /> : <Database size={13} />}
                    {value.label}
                  </button>
                ))}
              </div>

              <div className="grid grid-cols-1 gap-3 md:grid-cols-[1fr_2fr_120px]">
                <input
                  type="text"
                  placeholder="Nom (ex : dashboard)"
                  value={form.name}
                  onChange={(e) => setForm({ ...form, name: e.target.value })}
                  className={INPUT_CLASS}
                />
                <input
                  type="text"
                  placeholder="Image (ex : docker.io/utilisateur/app:1.0)"
                  value={form.image}
                  onChange={(e) => setForm({ ...form, image: e.target.value })}
                  className={INPUT_CLASS}
                />
                <input
                  type="number"
                  min="1024"
                  max="65535"
                  placeholder="Port"
                  value={form.port}
                  onChange={(e) => setForm({ ...form, port: e.target.value })}
                  className={INPUT_CLASS}
                />
              </div>

              <label className="flex items-center gap-2 text-sm font-medium text-gray-700">
                <input
                  type="checkbox"
                  checked={form.internal}
                  onChange={(e) => setForm({ ...form, internal: e.target.checked })}
                  className="h-4 w-4 accent-purple-700"
                />
                Interne : pas d'adresse publique, seuls les applications, notebooks et tâches Airflow de l'environnement y
                accèdent (base de données)
              </label>

              <div className="grid grid-cols-1 gap-3 md:grid-cols-[2fr_1fr]">
                <input
                  type="text"
                  placeholder="Volume : dossier des données dans le conteneur (ex : /data), vide = sans volume"
                  value={form.volumePath}
                  onChange={(e) => setForm({ ...form, volumePath: e.target.value })}
                  className={INPUT_CLASS}
                />
                <div className="flex items-center gap-2">
                  <input
                    type="number"
                    min="1"
                    placeholder="Taille"
                    value={form.volumeSize}
                    disabled={!form.volumePath.trim()}
                    onChange={(e) => setForm({ ...form, volumeSize: e.target.value })}
                    className={`${INPUT_CLASS} w-full disabled:opacity-50`}
                  />
                  <span className="text-sm font-medium text-gray-500">Gi</span>
                </div>
              </div>

              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <span className="text-sm font-semibold text-gray-700">Variables d'environnement</span>
                  <button
                    type="button"
                    onClick={addVariable}
                    className="inline-flex items-center gap-1 rounded-lg border border-gray-200 px-2 py-1 text-xs font-semibold text-gray-600 transition hover:border-purple-200 hover:text-purple-700"
                  >
                    <Plus size={13} />
                    Ajouter
                  </button>
                </div>
                {form.variables.map((variable, index) => (
                  <div key={index} className="grid grid-cols-[1fr_2fr_auto] gap-2">
                    <input
                      type="text"
                      placeholder="NOM"
                      value={variable.name}
                      onChange={(e) => setVariable(index, "name", e.target.value)}
                      className={`${INPUT_CLASS} font-mono`}
                    />
                    <input
                      type="text"
                      placeholder="valeur"
                      value={variable.value}
                      onChange={(e) => setVariable(index, "value", e.target.value)}
                      className={`${INPUT_CLASS} font-mono`}
                    />
                    <button
                      type="button"
                      onClick={() => removeVariable(index)}
                      className="inline-flex h-11 w-11 items-center justify-center rounded-xl border border-gray-200 text-gray-400 transition hover:border-red-200 hover:text-red-600"
                    >
                      <X size={15} />
                    </button>
                  </div>
                ))}
                {form.variables.length > 0 && (
                  <p className="text-xs font-medium text-amber-700">
                    Notez les mots de passe avant de déployer : les variables ne sont plus affichées ensuite.
                  </p>
                )}
              </div>

              <div className="flex flex-wrap items-center justify-between gap-3">
                <p className="text-xs font-medium text-gray-500">
                  {previewAddress && (
                    <>
                      Adresse : <span className="font-mono text-gray-700">{previewAddress}</span>
                    </>
                  )}
                </p>
                <button
                  type="submit"
                  disabled={creating || !name || !form.image.trim() || !form.port}
                  className="inline-flex h-11 items-center justify-center gap-2 rounded-xl bg-purple-700 px-5 text-sm font-semibold text-white transition hover:bg-purple-800 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  <Rocket size={15} />
                  Déployer
                </button>
              </div>
            </form>
          )}

          <div className="mt-5 rounded-xl border border-gray-100 bg-gray-50 p-4 text-xs leading-relaxed text-gray-500">
            L'image doit être sur un registre public, tourner sans root (elle est lancée avec l'UID 1000) et écouter
            sur le port indiqué (1024 ou plus). Une application publique est servie à la racine de son propre domaine
            (variable <span className="font-mono text-gray-700">DATALAKE_APP_URL</span>). Exemple pour Streamlit :{" "}
            <span className="font-mono text-gray-700">streamlit run app.py --server.port $DATALAKE_APP_PORT</span>. Les
            applications de l'environnement se joignent par{" "}
            <span className="font-mono text-gray-700">&lt;nom&gt;:&lt;port&gt;</span>, par exemple{" "}
            <span className="font-mono text-gray-700">postgresql://app:&lt;mot de passe&gt;@postgres:5432/app</span>.
            Hors de l'environnement, elles n'ont accès qu'à internet : ni au stockage du lac, ni aux autres services.
          </div>
        </section>

        {/* 2. APPLICATIONS OF THE ENVIRONMENT */}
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
              <div key={application.name} className="px-6 py-4">
                <div className="flex flex-col gap-3 md:flex-row md:items-center md:justify-between">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      {application.status === "running" && application.url ? (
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
                      {application.internal && (
                        <span className="inline-flex items-center gap-1 rounded-md border border-gray-200 bg-gray-50 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide text-gray-500">
                          <Lock size={10} />
                          Interne
                        </span>
                      )}
                    </div>
                    <p className="mt-1 break-all text-xs text-gray-400">
                      {application.internal ? (
                        <span className="font-mono text-gray-600">{application.internal_address}</span>
                      ) : (
                        application.url && <span className="font-mono text-gray-600">{application.url}</span>
                      )}
                      {" · "}
                      {application.image}
                      {application.owner ? ` · ${application.owner}` : ""}
                      {application.created_at ? ` · ${new Date(application.created_at).toLocaleDateString()}` : ""}
                    </p>
                    {application.cluster_address && (
                      <p className="mt-1 break-all text-xs text-gray-400">
                        Notebooks / Airflow : <span className="font-mono text-gray-600">{application.cluster_address}</span>
                      </p>
                    )}
                    {application.volume_path && (
                      <p className="mt-1 inline-flex items-center gap-1 text-xs text-gray-400">
                        <HardDrive size={12} />
                        <span className="font-mono">{application.volume_path}</span>
                      </p>
                    )}
                    {application.message && (
                      <p className="mt-1 break-all text-xs font-medium text-red-600">{application.message}</p>
                    )}
                  </div>

                  {canManage && (
                    <div className="flex shrink-0 items-center gap-2">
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
                      {application.can_delete && (
                        <button
                          onClick={() => setRemoval({ name: application.name, typedName: "", deleteVolume: false })}
                          className="inline-flex items-center gap-1 rounded-lg border border-gray-200 px-3 py-1.5 text-xs font-semibold text-gray-500 transition hover:border-red-200 hover:text-red-600"
                        >
                          <Trash2 size={13} />
                          Supprimer
                        </button>
                      )}
                    </div>
                  )}
                </div>

                {removal && removal.name === application.name && (
                  <div className="mt-3 space-y-3 rounded-xl border border-red-100 bg-red-50 p-4">
                    <p className="text-sm font-semibold text-red-700">
                      Supprimer l'application {application.name} ? Son adresse, ses variables et son conteneur sont
                      supprimés.
                    </p>
                    {application.volume_path && (
                      <label className="flex items-start gap-2 text-sm font-medium text-red-700">
                        <input
                          type="checkbox"
                          checked={removal.deleteVolume}
                          onChange={(e) => setRemoval({ ...removal, deleteVolume: e.target.checked })}
                          className="mt-0.5 h-4 w-4 accent-red-600"
                        />
                        Supprimer aussi le volume ({application.volume_path}). Sinon il est gardé : une application
                        recréée avec le même nom retrouve ses données, et il compte toujours dans le quota.
                      </label>
                    )}
                    <div className="flex flex-wrap items-center gap-2">
                      <input
                        type="text"
                        placeholder={`Tapez ${application.name} pour confirmer`}
                        value={removal.typedName}
                        onChange={(e) => setRemoval({ ...removal, typedName: e.target.value })}
                        className="h-9 rounded-lg border border-red-200 bg-white px-3 text-sm font-medium text-gray-700 outline-none ring-red-200 transition focus:ring-2"
                      />
                      <button
                        onClick={handleDelete}
                        disabled={removing || removal.typedName !== application.name}
                        className="inline-flex h-9 items-center gap-1 rounded-lg bg-red-600 px-3 text-xs font-semibold text-white transition hover:bg-red-700 disabled:cursor-not-allowed disabled:opacity-50"
                      >
                        <Trash2 size={13} />
                        Confirmer la suppression
                      </button>
                      <button
                        onClick={() => setRemoval(null)}
                        className="inline-flex h-9 items-center rounded-lg border border-gray-200 bg-white px-3 text-xs font-semibold text-gray-600 transition hover:text-gray-800"
                      >
                        Annuler
                      </button>
                    </div>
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
