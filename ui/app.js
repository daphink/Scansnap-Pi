import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import htm from "htm";

const html = htm.bind(React.createElement);

const language = document.documentElement.lang;
const locale = navigator.languages?.find(tag => tag.toLowerCase().split("-")[0] === language) || language;
const messages = JSON.parse(document.getElementById("translations").textContent);

function t(key, values = {}) {
  return messages[key].replace(/\{(\w+)\}/g, (_, name) => values[name]);
}

const logDate = new Intl.DateTimeFormat(locale, { timeZone: "UTC" });
const logTime = new Intl.DateTimeFormat(locale, { timeZone: "UTC", timeStyle: "medium" });

const defaults = {
  scan_source: "ADF Duplex",
  scan_mode: "Auto",
  scan_storage_level: "balanced",
  scan_auto_paper: "1",
  scan_resolution: "300",
  ocr_lang: "deu+eng",
  scan_page_width: "210",
  scan_page_height: "297",
  blank_stddev: "6",
  scan_keep_raw: "0",
  nextcloud_url: "",
  nextcloud_user: "",
  nextcloud_folder: "Scans",
};

const scanProfiles = [
  ["Auto", t("profile.auto")],
  ["Lineart", t("profile.lineart")],
  ["Gray", t("profile.gray")],
  ["Color", t("profile.color")],
];
const profileLabels = Object.fromEntries(scanProfiles);
const storageLevels = [
  ["compact", "profile.storageCompact", "profile.storageCompactHint"],
  ["balanced", "profile.storageBalanced", "profile.storageBalancedHint"],
  ["maximum", "profile.storageMaximum", "profile.storageMaximumHint"],
];
const scanPhaseLabels = {
  starting: t("phase.starting"),
  scan: t("phase.scan"),
  processing: t("phase.processing"),
  queued: t("phase.queued"),
  done: t("phase.done"),
  cancelled: t("phase.cancelled"),
  error: t("phase.error"),
};

async function api(path, options = {}) {
  const response = await fetch(path, {
    credentials: "same-origin",
    ...options,
    headers: { "Content-Type": "application/json", "Accept-Language": language, ...options.headers },
  });
  const data = response.headers.get("content-type")?.includes("application/json")
    ? await response.json()
    : {};
  if (response.status === 401 && path !== "/api/login") {
    window.dispatchEvent(new Event("scansnap-logout"));
    throw new Error(t("session.expired"));
  }
  if (!response.ok) throw new Error(data.error || data.message || t("request.failed", { status: response.status }));
  return data;
}

function Icon({ name, className = "" }) {
  const paths = {
    scan: html`<path d="M4 7V5a1 1 0 0 1 1-1h2M17 4h2a1 1 0 0 1 1 1v2M20 17v2a1 1 0 0 1-1 1h-2M7 20H5a1 1 0 0 1-1-1v-2M4 12h16M8 9v6m4-6v6m4-6v6"/>`,
    cloud: html`<path d="M7 18a4 4 0 1 1 .8-7.92A5.5 5.5 0 0 1 18.5 11H19a3 3 0 1 1 0 6h-1M12 12v8m-3-3 3 3 3-3"/>`,
    save: html`<path d="M5 4h12l3 3v13H4V4h1Zm2 0v6h9V4M8 20v-7h8v7"/>`,
    refresh: html`<path d="M20 7v5h-5M4 17v-5h5m-4.1-3A8 8 0 0 1 18 7l2 5M4 12l2 5a8 8 0 0 0 13.1-2"/>`,
    cancel: html`<path d="M6 6l12 12M18 6 6 18"/>`,
    logout: html`<path d="M10 17l5-5-5-5m5 5H3m9-9h7a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-7"/>`,
    file: html`<path d="M6 3h8l5 5v13H6V3Zm8 0v5h5M9 13h7M9 17h7"/>`,
    folder: html`<path d="M3 7a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7Zm0 4h18"/>`,
  };
  return html`<svg className=${`h-4 w-4 shrink-0 ${className}`} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">${paths[name]}</svg>`;
}

function Toggle({ checked, onChange, label, detail }) {
  return html`
    <label className="flex cursor-pointer items-center justify-between gap-5 py-3">
      <span className="min-w-0">
        <span className="block text-sm font-medium text-zinc-200">${label}</span>
        ${detail && html`<span className="mt-1 block text-xs text-zinc-500">${detail}</span>`}
      </span>
      <span className=${`relative inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-colors duration-200 focus-within:ring-4 focus-within:ring-emerald-400/20 ${checked ? "bg-emerald-400" : "bg-zinc-700"}`}>
        <input className="peer sr-only" type="checkbox" checked=${checked} onChange=${onChange} aria-label=${label} />
        <span className=${`pointer-events-none absolute left-0.5 h-5 w-5 rounded-full bg-white shadow transition-transform duration-200 ${checked ? "translate-x-5" : "translate-x-0"}`}></span>
      </span>
    </label>
  `;
}

function ThemeSwitcher({ mode, onChange }) {
  const choices = [["system", t("theme.system")], ["light", t("theme.light")], ["dark", t("theme.dark")]];
  return html`
    <div role="group" aria-label=${t("theme.label")} className="inline-flex shrink-0 items-center gap-0.5 rounded-lg border border-white/10 bg-zinc-950/50 p-1">
      ${choices.map(([value, label]) => html`<button key=${value} type="button" aria-pressed=${mode === value} onClick=${() => onChange(value)} className=${`rounded-md px-2.5 py-1.5 text-xs font-medium transition ${mode === value ? "bg-white/10 text-zinc-100 shadow-sm" : "text-zinc-500 hover:bg-white/5 hover:text-zinc-200"}`}>${label}</button>`)}
    </div>
  `;
}

function ConfigPage() {
  const [themeMode, setThemeMode] = useState(() => window.localStorage.getItem("scansnap-theme") || "system");
  const [ready, setReady] = useState(false);
  const [authenticated, setAuthenticated] = useState(false);
  const [setupRequired, setSetupRequired] = useState(false);
  const [loginPassword, setLoginPassword] = useState("");
  const [loginError, setLoginError] = useState("");
  const [config, setConfig] = useState(defaults);
  const [nextcloudPassword, setNextcloudPassword] = useState("");
  const [passwordConfigured, setPasswordConfigured] = useState(false);
  const [folderPickerOpen, setFolderPickerOpen] = useState(false);
  const [folderPath, setFolderPath] = useState("");
  const [folderEntries, setFolderEntries] = useState([]);
  const [folderLoading, setFolderLoading] = useState(false);
  const [folderError, setFolderError] = useState("");
  const [scanner, setScanner] = useState({ available: false, devices: [], message: t("scanner.checking") });
  const [scanbd, setScanbd] = useState("unknown");
  const [job, setJob] = useState({ state: "idle", message: t("job.idle") });
  const [queue, setQueue] = useState([]);
  const [scanLog, setScanLog] = useState([]);
  const [scanLogLoading, setScanLogLoading] = useState(false);
  const [scanLogError, setScanLogError] = useState("");
  const [scanLogSort, setScanLogSort] = useState({ key: "date", direction: "desc" });
  const [message, setMessage] = useState("");
  const [messageError, setMessageError] = useState(false);
  const [toast, setToast] = useState(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const preference = window.matchMedia("(prefers-color-scheme: dark)");
    const applyTheme = () => {
      document.documentElement.dataset.theme = themeMode === "system" ? (preference.matches ? "dark" : "light") : themeMode;
      window.localStorage.setItem("scansnap-theme", themeMode);
    };
    applyTheme();
    preference.addEventListener("change", applyTheme);
    return () => preference.removeEventListener("change", applyTheme);
  }, [themeMode]);

  function notify(text, error = false) {
    setToast({ text, error });
    window.clearTimeout(notify.timeout);
    notify.timeout = window.setTimeout(() => setToast(null), 4200);
  }

  function update(field, value) {
    setConfig(current => ({ ...current, [field]: value }));
  }

  async function loadScanLog() {
    const data = await api("/api/log");
    setScanLog(data.entries);
    setScanLogError("");
  }

  function sortScanLog(key) {
    setScanLogSort(current => ({
      key,
      direction: current.key === key ? (current.direction === "asc" ? "desc" : "asc") : (key === "message" ? "asc" : "desc"),
    }));
  }

  async function refreshScanLog() {
    setScanLogLoading(true);
    try {
      await loadScanLog();
    } catch (error) {
      setScanLogError(error.message);
    } finally {
      setScanLogLoading(false);
    }
  }

  async function loadConfig() {
    const data = await api("/api/config");
    setConfig({
      ...defaults,
      ...data,
      scan_source: data.scan_source || defaults.scan_source,
      scan_mode: data.scan_mode || defaults.scan_mode,
      scan_storage_level: data.scan_storage_level || defaults.scan_storage_level,
      scan_auto_paper: data.scan_auto_paper || defaults.scan_auto_paper,
      scan_resolution: data.scan_resolution || defaults.scan_resolution,
      ocr_lang: data.ocr_lang || defaults.ocr_lang,
      scan_page_width: data.scan_page_width || defaults.scan_page_width,
      scan_page_height: data.scan_page_height || defaults.scan_page_height,
      blank_stddev: data.blank_stddev || defaults.blank_stddev,
      scan_keep_raw: data.scan_keep_raw || defaults.scan_keep_raw,
      nextcloud_folder: data.nextcloud_folder || defaults.nextcloud_folder,
    });
    setPasswordConfigured(data.nextcloud_password_set);
  }

  async function refreshStatus() {
    const data = await api("/api/status");
    setScanner(data.scanner);
    setScanbd(data.scanbd);
    setQueue(data.queue || []);
    if (data.job.state !== "idle") setJob(data.job);
    await loadScanLog();
  }

  useEffect(() => {
    let live = true;
    api("/api/session")
      .then(async session => {
        if (!live) return;
        setSetupRequired(Boolean(session.setup_required));
        if (session.authenticated) {
          setAuthenticated(true);
          await loadConfig();
          await refreshStatus();
        }
      })
      .catch(error => live && setLoginError(error.message))
      .finally(() => live && setReady(true));
    const onLogout = () => setAuthenticated(false);
    window.addEventListener("scansnap-logout", onLogout);
    return () => {
      live = false;
      window.removeEventListener("scansnap-logout", onLogout);
    };
  }, []);

  useEffect(() => {
    if (!authenticated) return undefined;
    let live = true;
    const poll = async () => {
      try {
        await refreshStatus();
        if (!live) return;
      } catch (error) {
        if (live) setJob(current => current.state === "idle" ? { ...current, message: error.message } : current);
      }
    };
    const timer = window.setInterval(poll, 4000);
    return () => {
      live = false;
      window.clearInterval(timer);
    };
  }, [authenticated]);

  async function login(event) {
    event.preventDefault();
    setLoginError("");
    try {
      await api(setupRequired ? "/api/setup" : "/api/login", {
        method: "POST", body: JSON.stringify({ password: loginPassword }),
      });
      setLoginPassword("");
      setSetupRequired(false);
      setAuthenticated(true);
      await loadConfig();
      await refreshStatus();
    } catch (error) {
      setLoginError(error.message);
      if (setupRequired) {
        const session = await api("/api/session").catch(() => null);
        if (session && !session.setup_required) {
          setSetupRequired(false);
          setLoginPassword("");
        }
      }
    }
  }

  async function saveConfig(quiet = false) {
    const payload = { ...config, nextcloud_password: nextcloudPassword };
    const result = await api("/api/config", { method: "PUT", body: JSON.stringify(payload) });
    setNextcloudPassword("");
    setPasswordConfigured(result.config.nextcloud_password_set);
    setMessage(t("settings.savedOnPi"));
    setMessageError(false);
    if (!quiet) notify(t("settings.saved"));
  }

  async function checkScanner() {
    setBusy(true);
    try {
      const result = await api("/api/test/scanner", { method: "POST", body: "{}" });
      notify(result.busy ? result.message : t("scanner.found"));
      await refreshStatus();
    } catch (error) {
      notify(error.message, true);
    } finally {
      setBusy(false);
    }
  }

  async function checkNextcloud() {
    setBusy(true);
    try {
      await saveConfig(true);
      const result = await api("/api/test/nextcloud", { method: "POST", body: "{}" });
      notify(result.message);
    } catch (error) {
      notify(error.message, true);
    } finally {
      setBusy(false);
    }
  }

  async function browseNextcloudFolders(path) {
    setFolderLoading(true);
    setFolderError("");
    try {
      const result = await api("/api/nextcloud/folders", { method: "POST", body: JSON.stringify({ path }) });
      setFolderPath(result.path);
      setFolderEntries(result.folders);
    } catch (error) {
      setFolderError(error.message);
      setFolderEntries([]);
    } finally {
      setFolderLoading(false);
    }
  }

  async function openFolderPicker() {
    setBusy(true);
    setFolderPickerOpen(true);
    setFolderPath("");
    setFolderEntries([]);
    try {
      await saveConfig(true);
      await browseNextcloudFolders("");
    } catch (error) {
      setFolderError(error.message);
    } finally {
      setBusy(false);
    }
  }

  async function startScan(testOnly) {
    setBusy(true);
    setJob(current => ({ ...current, message: t("settings.saving") }));
    try {
      await saveConfig(true);
      const result = await api(testOnly ? "/api/scan/test" : "/api/scan", { method: "POST", body: "{}" });
      setJob(result.job);
      await refreshStatus();
    } catch (error) {
      setJob(current => ({ ...current, message: error.message }));
      notify(error.message, true);
    } finally {
      setBusy(false);
    }
  }

  async function cancelScan() {
    if (!window.confirm(t("scan.confirmCancel"))) return;
    setBusy(true);
    try {
      const result = await api("/api/scan/cancel", { method: "POST", body: "{}" });
      setJob(result.job);
      notify(result.message);
      await refreshStatus();
    } catch (error) {
      notify(error.message, true);
    } finally {
      setBusy(false);
    }
  }

  async function logout() {
    try {
      await api("/api/logout", { method: "POST", body: "{}" });
    } finally {
      setAuthenticated(false);
      setReady(true);
    }
  }

  const duplex = config.scan_source === "ADF Duplex";
  const hardwareScanRunning = scanner.busy && job.state !== "running";
  const running = job.state === "running" || scanner.busy;
  let lastScanStatus = t("scan.none");
  if (running) {
    lastScanStatus = hardwareScanRunning ? t("scan.buttonFeed") : (scanPhaseLabels[job.phase] || t("scan.running"));
  } else if (job.state === "queued") {
    lastScanStatus = scanPhaseLabels[job.phase];
  } else if (job.state === "expired") {
    lastScanStatus = t("scan.expired");
  } else if (job.finished_at) {
    lastScanStatus = { done: t("scan.completed"), cancelled: t("phase.cancelled") }[job.state] || t("scan.failed");
  }
  const pendingCount = queue.filter(entry => entry.state === "queued").length;
  const processingCount = queue.filter(entry => entry.state === "processing").length;
  const currentStatusMessage = hardwareScanRunning
    ? (scanLog.length ? scanLog[scanLog.length - 1].message : t("scan.buttonRunning"))
    : job.message;
  const sortedScanLog = scanLog
    .map((entry, index) => ({ entry, index }))
    .sort((left, right) => {
      const leftValue = scanLogSort.key === "date"
        ? left.entry.timestamp.slice(0, 10)
        : scanLogSort.key === "time"
          ? left.entry.timestamp.slice(11)
          : scanLogSort.key === "message"
            ? left.entry.message
            : left.entry.timestamp;
      const rightValue = scanLogSort.key === "date"
        ? right.entry.timestamp.slice(0, 10)
        : scanLogSort.key === "time"
          ? right.entry.timestamp.slice(11)
          : scanLogSort.key === "message"
            ? right.entry.message
            : right.entry.timestamp;
      const comparison = leftValue.localeCompare(rightValue, locale, { numeric: true, sensitivity: "base" });
      if (comparison) return comparison * (scanLogSort.direction === "asc" ? 1 : -1);
      return right.index - left.index;
    })
    .map(item => item.entry);

  if (!ready) return html`<div className="grid min-h-screen place-items-center text-sm text-zinc-500">${t("scanner.loading")}</div>`;
  if (!authenticated) return html`
    <main className="grid min-h-[calc(100vh-72px)] place-items-center px-4 py-10">
      <form onSubmit=${login} className="w-full max-w-md rounded-2xl border border-white/10 bg-zinc-900/70 p-8 shadow-2xl shadow-black/30 backdrop-blur-2xl sm:p-10">
        <div className="mb-8 flex flex-wrap items-center justify-between gap-3">
          <div className="flex min-w-0 items-center gap-3"><img src="/favicon.svg" alt="" className="h-11 w-11 shrink-0" /><span><span className="block text-sm font-semibold text-zinc-100">ScanSnap Pi</span><span className="mt-0.5 block text-xs text-zinc-500">${t("login.tagline")}</span></span></div>
          ${React.createElement(ThemeSwitcher, { mode: themeMode, onChange: setThemeMode })}
        </div>
        ${!setupRequired && html`<div className="mb-2 text-xs font-semibold uppercase tracking-wide text-emerald-300">${t("login.heading")}</div>`}
        <h1 className="mb-2 text-3xl font-semibold tracking-tight text-white">${t(setupRequired ? "setup.title" : "login.title")}</h1>
        <p className="mb-7 text-sm leading-6 text-zinc-400">${t(setupRequired ? "setup.intro" : "login.intro")}</p>
        <label className="mb-2 block text-sm font-medium text-zinc-300" htmlFor="loginPassword">${t("login.password")}</label>
        <input id="loginPassword" type="password" autoComplete=${setupRequired ? "new-password" : "current-password"} required value=${loginPassword} onChange=${event => setLoginPassword(event.target.value)} className="h-11 w-full rounded-lg border border-white/10 bg-zinc-950/70 px-3 text-sm text-zinc-100 outline-none transition placeholder:text-zinc-600 hover:border-white/20 focus:border-emerald-300/60 focus:ring-4 focus:ring-emerald-400/10" />
        <button type="submit" className="mt-4 inline-flex h-11 w-full items-center justify-center gap-2 rounded-lg bg-emerald-300 px-4 text-sm font-semibold text-emerald-950 transition hover:-translate-y-0.5 hover:bg-emerald-200 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-emerald-200">${t(setupRequired ? "setup.submit" : "login.submit")}</button>
        ${loginError && html`<p className="mt-4 text-sm text-rose-300" role="alert">${loginError}</p>`}
      </form>
    </main>
  `;

  return html`
    <div className="mx-auto grid max-w-7xl gap-8 px-4 py-8 sm:px-6 lg:grid-cols-[190px_minmax(0,1fr)] lg:gap-10 lg:px-8 lg:py-10">
      <aside className="min-w-0">
        <nav className="flex gap-1 overflow-x-auto lg:sticky lg:top-24 lg:grid lg:overflow-visible" aria-label=${t("nav.main")}>
          <a className="rounded-lg border border-emerald-300/15 bg-emerald-400/10 px-3 py-2 text-sm font-medium text-emerald-200" href="#overview">${t("nav.overview")}</a>
          <a className="rounded-lg px-3 py-2 text-sm text-zinc-400 transition hover:bg-white/5 hover:text-zinc-100" href="#scan">${t("nav.scan")}</a>
          <a className="rounded-lg px-3 py-2 text-sm text-zinc-400 transition hover:bg-white/5 hover:text-zinc-100" href="#settings">${t("nav.settings")}</a>
          <a className="rounded-lg px-3 py-2 text-sm text-zinc-400 transition hover:bg-white/5 hover:text-zinc-100" href="#log">${t("nav.log")}</a>
        </nav>
      </aside>

      <main className="min-w-0">
        <header className="mb-7 flex flex-wrap items-end justify-between gap-4">
          <div>
            <div className="mb-2 text-xs font-semibold uppercase tracking-wide text-emerald-300">${scanner.available ? "ScanSnap iX500" : "ScanSnap Pi"}</div>
            <h1 className="mb-2 text-3xl font-semibold tracking-tight text-white sm:text-4xl">ScanSnap Pi</h1>
            <p className="m-0 text-sm text-zinc-400">${scanner.busy ? t("scanner.feeding") : scanner.available ? scanner.devices[0]?.replace(/^device `/, "").replace(/'.*$/, "") : t("scanner.manage")}</p>
          </div>
          <div className="flex flex-wrap items-center gap-2">${React.createElement(ThemeSwitcher, { mode: themeMode, onChange: setThemeMode })}<button type="button" onClick=${logout} className="inline-flex h-9 items-center gap-2 rounded-lg border border-white/10 bg-white/[0.03] px-3 text-sm font-medium text-zinc-300 transition hover:border-white/20 hover:bg-white/[0.07] hover:text-white">${React.createElement(Icon, { name: "logout" })}${t("login.logout")}</button></div>
        </header>

        <section id="overview" className="mb-8 grid overflow-hidden rounded-xl border border-white/10 bg-zinc-900/60 shadow-xl shadow-black/20 backdrop-blur-xl sm:grid-cols-3">
          ${React.createElement(Status, { label: t("scanner.label"), value: scanner.busy ? t("scanner.feed") : scanner.available ? t("scanner.ready") : t("scanner.missing"), ok: scanner.available, detail: scanner.busy ? scanner.message : scanner.available ? "FUJITSU ScanSnap iX500" : scanner.message })}
          ${React.createElement(Status, { label: t("scanner.button"), value: scanbd === "active" ? t("scanner.active") : t("scanner.inactive", { state: scanbd }), ok: scanbd === "active" })}
          ${React.createElement(Status, { label: t("scan.last"), value: lastScanStatus, detail: currentStatusMessage })}
        </section>

        <section id="scan" className="mb-9 scroll-mt-6">
          <div className="mb-4 flex flex-wrap items-end justify-between gap-3">
            <div><h2 className="mb-1 text-lg font-semibold text-white">${t("nav.scan")}</h2><p className="m-0 text-sm text-zinc-500">${t("scan.intro")}</p></div>
            <button type="button" disabled=${busy} onClick=${checkScanner} className="inline-flex h-9 items-center gap-2 rounded-lg border border-white/10 px-3 text-sm font-medium text-zinc-300 transition hover:border-emerald-300/30 hover:bg-emerald-400/5 hover:text-emerald-200 disabled:opacity-50">${React.createElement(Icon, { name: "refresh" })}${t("scanner.check")}</button>
          </div>
          <div className="rounded-xl border border-emerald-300/15 bg-gradient-to-br from-emerald-950/60 via-zinc-900/80 to-zinc-900/80 p-5 shadow-2xl shadow-black/20 backdrop-blur-xl sm:p-6">
            <div className="flex flex-wrap items-center justify-between gap-4">
              <div><div className="flex items-center gap-2 text-base font-semibold text-white">${React.createElement(Icon, { name: "scan", className: "text-emerald-300" })}${t("scan.job")}</div><p className="mb-0 mt-1 text-sm text-zinc-400">${config.scan_resolution} dpi · ${duplex ? t("scan.duplex") : t("scan.front")} · ${profileLabels[config.scan_mode] || config.scan_mode}</p></div>
              <span className=${`rounded-full border px-2.5 py-1 text-xs font-medium ${running ? "border-amber-300/20 bg-amber-300/10 text-amber-200" : "border-white/10 bg-white/[0.04] text-zinc-400"}`}>${running ? (hardwareScanRunning ? t("scan.buttonActive") : (scanPhaseLabels[job.phase] || t("scan.preparing"))) : t("scanner.ready")}</span>
            </div>
            <div className="mt-5 flex flex-col gap-2 sm:flex-row">
              <button type="button" disabled=${busy || running} onClick=${() => startScan(true)} className="inline-flex h-11 items-center justify-center gap-2 rounded-lg border border-white/10 bg-white/[0.06] px-4 text-sm font-semibold text-zinc-100 transition hover:border-white/20 hover:bg-white/10 disabled:cursor-wait disabled:opacity-50">${React.createElement(Icon, { name: "file" })}${t("scan.test")}</button>
              <button type="button" disabled=${busy || running} onClick=${() => startScan(false)} className="inline-flex h-11 items-center justify-center gap-2 rounded-lg bg-emerald-300 px-4 text-sm font-semibold text-emerald-950 shadow-lg shadow-emerald-950/30 transition hover:-translate-y-0.5 hover:bg-emerald-200 disabled:cursor-wait disabled:opacity-50">${React.createElement(Icon, { name: "cloud" })}${t("scan.save")}</button>
              ${running && html`<button type="button" disabled=${busy} onClick=${cancelScan} className="inline-flex h-11 items-center justify-center gap-2 rounded-lg border border-rose-300/30 bg-rose-400/10 px-4 text-sm font-semibold text-rose-200 transition hover:bg-rose-400/20 disabled:cursor-wait disabled:opacity-50">${React.createElement(Icon, { name: "cancel" })}${t("scan.cancel")}</button>`}
              ${job.kind === "test" && job.state === "done" && html`<a href="/api/scan/test/latest.pdf" className="inline-flex h-11 items-center justify-center rounded-lg px-3 text-sm font-medium text-emerald-200 hover:bg-emerald-400/10">${t("scan.openTest")}</a>`}
            </div>
            <div className="mt-4 min-h-5 border-t border-white/[0.07] pt-3 text-sm text-zinc-400" role="status" aria-live="polite">${currentStatusMessage}</div>
          </div>
          <div className="mt-6 min-w-0">
            <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
              <h3 className="m-0 text-sm font-semibold text-zinc-200">${t("queue.title")}</h3>
              <span className="text-xs text-zinc-500" role="status">${t("queue.counts", { pending: pendingCount, processing: processingCount })}</span>
            </div>
            ${queue.length ? html`<ul className="m-0 list-none divide-y divide-white/[0.07] p-0">
              ${[...queue].reverse().map(entry => html`<li key=${entry.id} className="flex min-w-0 flex-wrap items-start justify-between gap-2 py-3 text-sm">
                <div className="min-w-0 flex-1"><span className="font-medium text-zinc-200">${entry.kind === "test" ? t("queue.test") : t("queue.document")} · ${new Date(entry.created_at / 1000000).toLocaleString(locale)}</span><p className="mb-0 mt-1 break-words text-xs text-zinc-500">${entry.message}</p></div>
                <span className=${`shrink-0 text-xs ${entry.state === "error" ? "text-rose-300" : entry.state === "done" ? "text-emerald-300" : "text-amber-200"}`}>${entry.state === "queued" ? t("queue.waiting") : entry.state === "processing" ? t("queue.processing") : entry.state === "done" ? t("scan.completed") : t("scan.failed")}</span>
              </li>`)}
            </ul>` : html`<p className="m-0 text-sm text-zinc-500">${t("queue.empty")}</p>`}
          </div>
        </section>

        <section id="settings" className="scroll-mt-6">
          <div className="mb-4 flex flex-wrap items-end justify-between gap-3">
            <div><h2 className="mb-1 text-lg font-semibold text-white">${t("nav.settings")}</h2><p className="m-0 text-sm text-zinc-500">${t("settings.intro")}</p></div>
            <button type="button" disabled=${busy} onClick=${checkNextcloud} className="inline-flex h-9 items-center gap-2 rounded-lg border border-white/10 px-3 text-sm font-medium text-zinc-300 transition hover:border-emerald-300/30 hover:bg-emerald-400/5 hover:text-emerald-200 disabled:opacity-50">${React.createElement(Icon, { name: "cloud" })}${t("cloud.test")}</button>
          </div>
          <form onSubmit=${async event => { event.preventDefault(); setBusy(true); try { await saveConfig(); } catch (error) { setMessage(error.message); setMessageError(true); } finally { setBusy(false); } }} className="overflow-hidden rounded-xl border border-white/10 bg-zinc-900/60 shadow-2xl shadow-black/20 backdrop-blur-xl">
            <div className="grid gap-8 p-5 sm:p-6 lg:grid-cols-2">
              <section className="min-w-0">
                <div className="mb-5 flex items-center gap-2 border-b border-white/[0.08] pb-3 text-sm font-semibold text-zinc-200"><${Icon} name="scan" className="text-emerald-300" />${t("profile.label")}</div>
                <div className="mb-4 grid grid-cols-2 gap-3">
                  <div className="rounded-lg border border-white/10 bg-zinc-950/50 p-3">${React.createElement(Toggle, { checked: duplex, onChange: event => update("scan_source", event.target.checked ? "ADF Duplex" : "ADF Front"), label: t("profile.duplex"), detail: t("profile.bothSides") })}</div>
                  <div className="rounded-lg border border-white/10 bg-zinc-950/50 p-3">${React.createElement(Toggle, { checked: Number(config.blank_stddev) > 0, onChange: event => update("blank_stddev", event.target.checked ? "6" : "0"), label: t("profile.removeBlank"), detail: t("profile.blankDetail") })}</div>
                </div>
                <div className="grid grid-cols-2 gap-4">
                  <div className="col-span-2 min-w-0">
                    <span className="mb-2 block text-xs font-medium text-zinc-400">${t("profile.label")}</span>
                    <div role="group" aria-label=${t("profile.label")} className="grid grid-cols-2 gap-1 rounded-lg border border-white/10 bg-zinc-950/50 p-1 sm:grid-cols-4">
                      ${scanProfiles.map(([value, label]) => html`<button key=${value} type="button" aria-pressed=${config.scan_mode === value} onClick=${() => update("scan_mode", value)} title=${value === "Auto" ? t("profile.autoHint") : value === "Color" ? t("profile.colorHint") : label} className=${`min-h-9 rounded-md px-2 text-xs font-medium transition ${config.scan_mode === value ? "bg-emerald-300 text-emerald-950 shadow-sm" : "text-zinc-400 hover:bg-white/5 hover:text-zinc-100"}`}>${label}</button>`)}
                    </div>
                    ${config.scan_mode === "Auto" && html`<p className="mb-0 mt-2 text-xs text-zinc-500">${t("profile.autoDetail")}</p>`}
                  </div>
                  <div className="col-span-2 min-w-0">
                    <span id="storageLevelLabel" className="mb-2 block text-xs font-medium text-zinc-400">${t("profile.storage")}</span>
                    <div role="group" aria-labelledby="storageLevelLabel" aria-describedby="storageLevelDetail" className="grid grid-cols-3 gap-1 rounded-lg border border-white/10 bg-zinc-950/50 p-1">
                      ${storageLevels.map(([value, label, hint]) => html`<button key=${value} type="button" aria-pressed=${config.scan_storage_level === value} onClick=${() => update("scan_storage_level", value)} title=${t(hint)} className=${`min-h-9 rounded-md px-2 text-xs font-medium transition ${config.scan_storage_level === value ? "bg-emerald-300 text-emerald-950 shadow-sm" : "text-zinc-400 hover:bg-white/5 hover:text-zinc-100"}`}>${t(label)}</button>`)}
                    </div>
                    <p id="storageLevelDetail" className="mb-0 mt-2 text-xs text-zinc-500">${t("profile.storageDetail")}</p>
                  </div>
                  <div className="col-span-2 rounded-lg border border-white/10 bg-zinc-950/30 px-3">${React.createElement(Toggle, { checked: config.scan_auto_paper !== "0", onChange: event => update("scan_auto_paper", event.target.checked ? "1" : "0"), label: t("profile.autoSize"), detail: t("profile.autoSizeDetail") })}</div>
                  ${React.createElement(SelectField, { id: "resolution", label: t("profile.resolution"), value: config.scan_resolution, onChange: value => update("scan_resolution", value), options: [["200", "200 dpi"], ["300", "300 dpi"], ["600", "600 dpi"]] })}
                  ${React.createElement(SelectField, { id: "ocr", label: t("profile.ocr"), value: config.ocr_lang, onChange: value => update("ocr_lang", value), options: [["deu+eng", t("profile.germanEnglish")], ["deu", t("profile.german")], ["eng", t("profile.english")]] })}
                  ${React.createElement(RangeField, { label: t("profile.blankThreshold"), value: config.blank_stddev, disabled: Number(config.blank_stddev) === 0, onChange: value => update("blank_stddev", value) })}
                  ${React.createElement(NumberField, { label: t("profile.width"), suffix: "mm", value: config.scan_page_width, disabled: config.scan_auto_paper !== "0", onChange: value => update("scan_page_width", value) })}
                  ${React.createElement(NumberField, { label: t("profile.height"), suffix: "mm", value: config.scan_page_height, disabled: config.scan_auto_paper !== "0", onChange: value => update("scan_page_height", value) })}
                  <div className="col-span-2 rounded-lg border border-white/10 bg-zinc-950/30 px-3">${React.createElement(Toggle, { checked: config.scan_keep_raw === "1", onChange: event => update("scan_keep_raw", event.target.checked ? "1" : "0"), label: t("profile.keepRaw"), detail: t("profile.keepRawDetail") })}</div>
                </div>
              </section>

              <section className="min-w-0">
                <div className="mb-5 flex items-center gap-2 border-b border-white/[0.08] pb-3 text-sm font-semibold text-zinc-200"><${Icon} name="cloud" className="text-emerald-300" />Nextcloud</div>
                <div className="grid gap-4">
                  ${React.createElement(TextField, { id: "ncUrl", label: t("cloud.url"), type: "url", placeholder: "https://cloud.example.com", value: config.nextcloud_url, onChange: value => update("nextcloud_url", value) })}
                  ${React.createElement(TextField, { id: "ncUser", label: t("cloud.user"), autoComplete: "username", value: config.nextcloud_user, onChange: value => update("nextcloud_user", value) })}
                  <div>
                    <label className="mb-2 block text-xs font-medium text-zinc-400" htmlFor="ncPassword">${t("cloud.password")} <span className="ml-1 text-emerald-300">${passwordConfigured ? t("cloud.passwordSaved") : t("cloud.passwordUnset")}</span></label>
                    <input id="ncPassword" type="password" autoComplete="new-password" placeholder=${t("cloud.passwordHint")} value=${nextcloudPassword} onChange=${event => setNextcloudPassword(event.target.value)} className="h-10 w-full rounded-lg border border-white/10 bg-zinc-950/60 px-3 text-sm text-zinc-100 outline-none transition placeholder:text-zinc-600 hover:border-white/20 focus:border-emerald-300/60 focus:ring-4 focus:ring-emerald-400/10" />
                  </div>
                  <div>
                    <label className="mb-2 block text-xs font-medium text-zinc-400" htmlFor="ncFolder">${t("cloud.folder")}</label>
                    <div className="flex min-w-0 flex-col gap-2 sm:flex-row">
                      <div id="ncFolder" className="flex h-10 min-w-0 flex-1 items-center truncate rounded-lg border border-white/10 bg-zinc-950/60 px-3 text-sm text-zinc-200" title=${config.nextcloud_folder}>${config.nextcloud_folder || t("cloud.noFolder")}</div>
                      <button type="button" disabled=${busy} onClick=${openFolderPicker} className="inline-flex h-10 shrink-0 items-center justify-center gap-2 rounded-lg border border-white/10 px-3 text-sm font-medium text-zinc-300 transition hover:border-emerald-300/30 hover:bg-emerald-400/5 hover:text-emerald-200 disabled:opacity-50">${React.createElement(Icon, { name: "folder" })}${t("cloud.pickFolder")}</button>
                    </div>
                  </div>
                </div>
              </section>
            </div>
            <div className="flex flex-col-reverse gap-3 border-t border-white/[0.08] bg-zinc-950/30 px-5 py-4 sm:flex-row sm:items-center sm:justify-between sm:px-6">
              <span className=${`min-h-5 text-xs ${messageError ? "text-rose-300" : "text-zinc-500"}`} role="status">${message}</span>
              <button type="submit" disabled=${busy} className="inline-flex h-10 items-center justify-center gap-2 rounded-lg bg-emerald-300 px-4 text-sm font-semibold text-emerald-950 transition hover:bg-emerald-200 disabled:opacity-50">${React.createElement(Icon, { name: "save" })}${t("settings.save")}</button>
            </div>
          </form>
        </section>

        <section id="log" className="mt-9 scroll-mt-6">
          <div className="mb-3 flex flex-wrap items-end justify-between gap-3">
            <div><h2 className="mb-1 text-lg font-semibold text-white">${t("log.title")}</h2><p className="m-0 text-sm text-zinc-500">${t("log.intro")}</p></div>
            <button type="button" disabled=${scanLogLoading} onClick=${refreshScanLog} className="inline-flex h-9 items-center gap-2 rounded-lg border border-white/10 px-3 text-sm font-medium text-zinc-300 transition hover:border-emerald-300/30 hover:bg-emerald-400/5 hover:text-emerald-200 disabled:opacity-50">${React.createElement(Icon, { name: "refresh" })}${t("log.refresh")}</button>
          </div>
          <div className="max-h-96 overflow-auto border-y border-white/[0.08] bg-zinc-950/30">
            <table className="w-full min-w-[560px] border-collapse text-left text-xs" aria-label=${t("log.title")}>
              <thead className="sticky top-0 bg-zinc-900 text-zinc-400">
                <tr>
                  ${[["date", t("log.date")], ["time", t("log.time")], ["message", t("log.event")]].map(([key, label]) => html`<th key=${key} scope="col" aria-sort=${scanLogSort.key === key ? (scanLogSort.direction === "asc" ? "ascending" : "descending") : "none"} className="border-b border-white/10 px-3 py-2 font-semibold"><button type="button" onClick=${() => sortScanLog(key)} className="inline-flex items-center gap-1.5 text-left hover:text-white">${label}<span aria-hidden="true">${scanLogSort.key === key ? (scanLogSort.direction === "asc" ? "↑" : "↓") : "↕"}</span></button></th>`)}
                </tr>
              </thead>
              <tbody className="font-mono text-zinc-300" aria-live="polite">
                ${scanLogError && html`<tr><td colSpan="3" className="px-3 py-4 text-rose-300">${scanLogError}</td></tr>`}
                ${!scanLogError && sortedScanLog.map((entry, index) => {
                  const timestamp = new Date(entry.timestamp.replace(" ", "T") + "Z");
                  const hasTimestamp = Number.isFinite(timestamp.getTime());
                  return html`<tr key=${`${entry.timestamp}-${index}`} className="border-b border-white/[0.05] last:border-0 hover:bg-white/[0.03]"><td className="whitespace-nowrap px-3 py-2 text-zinc-500">${hasTimestamp ? logDate.format(timestamp) : "—"}</td><td className="whitespace-nowrap px-3 py-2 text-zinc-500">${hasTimestamp ? logTime.format(timestamp) : "—"}</td><td className="whitespace-pre-wrap break-words px-3 py-2">${entry.message}</td></tr>`;
                })}
                ${!scanLogError && scanLog.length === 0 && html`<tr><td colSpan="3" className="px-3 py-4 text-zinc-500">${scanLogLoading ? t("log.loading") : t("log.empty")}</td></tr>`}
              </tbody>
            </table>
          </div>
        </section>
      </main>
    </div>
    ${folderPickerOpen && html`
      <div className="fixed inset-0 z-40 flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm" onMouseDown=${event => { if (event.target === event.currentTarget) setFolderPickerOpen(false); }}>
        <section role="dialog" aria-modal="true" aria-labelledby="folderPickerTitle" className="w-full max-w-lg overflow-hidden rounded-xl border border-white/10 bg-zinc-900 shadow-2xl shadow-black/50">
          <div className="flex items-center justify-between border-b border-white/[0.08] px-5 py-4">
            <div><h2 id="folderPickerTitle" className="m-0 text-base font-semibold text-white">${t("folder.title")}</h2><p className="mb-0 mt-1 text-xs text-zinc-500">${t("folder.intro")}</p></div>
            <button type="button" onClick=${() => setFolderPickerOpen(false)} className="rounded-lg px-3 py-2 text-sm text-zinc-400 transition hover:bg-white/5 hover:text-white">${t("folder.close")}</button>
          </div>
          <div className="px-5 py-4">
            <nav aria-label=${t("folder.path")} className="mb-3 flex flex-wrap items-center gap-1 text-sm">
              <button type="button" disabled=${folderLoading} onClick=${() => browseNextcloudFolders("")} className="rounded px-1.5 py-1 text-emerald-200 hover:bg-white/5 disabled:opacity-50">${t("folder.home")}</button>
              ${folderPath.split("/").filter(Boolean).map((part, index, parts) => html`<span key=${`${index}-${part}`} className="flex items-center gap-1 text-zinc-600"><span>/</span><button type="button" disabled=${folderLoading} onClick=${() => browseNextcloudFolders(parts.slice(0, index + 1).join("/"))} className="rounded px-1.5 py-1 text-emerald-200 hover:bg-white/5 disabled:opacity-50">${part}</button></span>`)}
            </nav>
            <div className="max-h-72 min-h-32 overflow-y-auto rounded-lg border border-white/10 bg-zinc-950/40" aria-live="polite">
              ${folderLoading && html`<p className="m-0 p-4 text-sm text-zinc-400">${t("folder.loading")}</p>`}
              ${!folderLoading && folderError && html`<p className="m-0 p-4 text-sm text-rose-300">${folderError}</p>`}
              ${!folderLoading && !folderError && folderEntries.length === 0 && html`<p className="m-0 p-4 text-sm text-zinc-500">${t("folder.empty")}</p>`}
              ${!folderLoading && !folderError && folderEntries.map(entry => html`<button key=${entry.path} type="button" onClick=${() => browseNextcloudFolders(entry.path)} className="flex w-full items-center gap-3 border-b border-white/[0.06] px-4 py-3 text-left text-sm text-zinc-200 transition last:border-0 hover:bg-white/[0.05]"><${Icon} name="folder" className="text-emerald-300" /><span className="min-w-0 flex-1 truncate">${entry.name}</span><span className="text-zinc-500">›</span></button>`)}
            </div>
            <p className="mb-0 mt-3 truncate text-xs text-zinc-500" title=${folderPath}>${t("folder.selection", { path: folderPath || t("folder.home") })}</p>
          </div>
          <div className="flex justify-end gap-2 border-t border-white/[0.08] bg-zinc-950/30 px-5 py-4">
            <button type="button" onClick=${() => setFolderPickerOpen(false)} className="h-10 rounded-lg px-3 text-sm font-medium text-zinc-400 transition hover:bg-white/5 hover:text-white">${t("folder.cancel")}</button>
            <button type="button" disabled=${!folderPath || folderLoading || !!folderError} onClick=${() => { update("nextcloud_folder", folderPath); setFolderPickerOpen(false); }} className="h-10 rounded-lg bg-emerald-300 px-4 text-sm font-semibold text-emerald-950 transition hover:bg-emerald-200 disabled:cursor-not-allowed disabled:opacity-40">${t("folder.select")}</button>
          </div>
        </section>
      </div>
    `}
    ${toast && html`<div className=${`fixed bottom-5 right-5 z-50 max-w-sm rounded-xl border px-4 py-3 text-sm shadow-2xl backdrop-blur-xl ${toast.error ? "border-rose-300/20 bg-rose-950/90 text-rose-100" : "border-white/10 bg-zinc-900/95 text-zinc-100"}`} role="status">${toast.text}</div>`}
  `;
}

function Status({ label, value, ok, detail }) {
  return html`
    <div className="min-w-0 border-white/[0.08] px-4 py-3.5 sm:border-r sm:px-5 sm:py-4 last:border-r-0">
      <div className="mb-2 text-[11px] font-semibold uppercase tracking-wide text-zinc-500">${label}</div>
      <div className="flex items-center gap-2 text-sm font-semibold text-zinc-100"><span className=${`h-2 w-2 shrink-0 rounded-full ${ok ? "bg-emerald-400 shadow-[0_0_10px_rgba(52,211,153,.55)]" : "bg-zinc-600"}`}></span><span>${value}</span></div>
      ${detail && html`<div className="mt-1 truncate text-xs text-zinc-500" title=${detail}>${detail}</div>`}
    </div>
  `;
}

function TextField({ id, label, value, onChange, type = "text", placeholder = "", autoComplete = "off" }) {
  return html`<div><label className="mb-2 block text-xs font-medium text-zinc-400" htmlFor=${id}>${label}</label><input id=${id} type=${type} value=${value} placeholder=${placeholder} autoComplete=${autoComplete} onChange=${event => onChange(event.target.value)} className="h-10 w-full rounded-lg border border-white/10 bg-zinc-950/60 px-3 text-sm text-zinc-100 outline-none transition placeholder:text-zinc-600 hover:border-white/20 focus:border-emerald-300/60 focus:ring-4 focus:ring-emerald-400/10" /></div>`;
}

function SelectField({ id, label, value, onChange, options }) {
  return html`<div><label className="mb-2 block text-xs font-medium text-zinc-400" htmlFor=${id}>${label}</label><select id=${id} value=${value} onChange=${event => onChange(event.target.value)} className="h-10 w-full rounded-lg border border-white/10 bg-zinc-950/60 px-3 text-sm text-zinc-100 outline-none transition hover:border-white/20 focus:border-emerald-300/60 focus:ring-4 focus:ring-emerald-400/10">${options.map(([option, text]) => html`<option key=${option} value=${option}>${text}</option>`)}</select></div>`;
}

function NumberField({ label, suffix, value, onChange, disabled = false }) {
  return html`<div><label className="mb-2 block text-xs font-medium text-zinc-400">${label} <span className="text-zinc-600">(${suffix})</span></label><input type="number" min="50" max="500" step="1" inputMode="numeric" disabled=${disabled} value=${value} onChange=${event => onChange(event.target.value)} className="h-10 w-full rounded-lg border border-white/10 bg-zinc-950/60 px-3 text-sm text-zinc-100 outline-none transition hover:border-white/20 focus:border-emerald-300/60 focus:ring-4 focus:ring-emerald-400/10 disabled:cursor-not-allowed disabled:opacity-40" /></div>`;
}

function RangeField({ label, value, onChange, disabled }) {
  return html`<div><div className="mb-2 flex items-center justify-between gap-2"><label className="m-0 text-xs font-medium text-zinc-400">${label}</label><output className="text-xs font-semibold tabular-nums text-emerald-200">${disabled ? t("profile.off") : value}</output></div><input type="range" min="0" max="20" step="0.5" disabled=${disabled} value=${disabled ? "0" : value} onChange=${event => onChange(event.target.value)} className="h-2 w-full cursor-pointer accent-emerald-300 disabled:cursor-not-allowed disabled:opacity-30" /></div>`;
}

class AppBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(error) {
    return { error };
  }

  componentDidCatch(error) {
    console.error("ScanSnap UI render failed", error);
  }

  render() {
    if (this.state.error) {
      return React.createElement("main", { className: "mx-auto max-w-xl p-8 text-sm text-rose-200", role: "alert" }, t("app.failed"));
    }
    return this.props.children;
  }
}

createRoot(document.getElementById("app")).render(React.createElement(AppBoundary, null, React.createElement(ConfigPage)));
