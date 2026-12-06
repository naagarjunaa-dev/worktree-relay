import { type FormEvent, useCallback, useEffect, useState } from "react";
import {
  BellRinging,
  Cpu,
  Devices,
  FolderOpen,
  Key,
  ShieldCheck,
  Sun,
  Moon,
} from "@phosphor-icons/react";
import {
  completePairing,
  fetchDevices,
  fetchProviders,
  fetchVapidPublicKey,
  getStoredToken,
  revokeDevice,
  savePushSubscription,
  setStoredToken,
  startPairing,
} from "../api";
import type { DeviceInfo, ProvidersResponse } from "../types";

function urlBase64ToUint8Array(base64String: string): Uint8Array {
  const padding = "=".repeat((4 - (base64String.length % 4)) % 4);
  const base64 = (base64String + padding).replace(/-/g, "+").replace(/_/g, "/");
  const raw = atob(base64);
  const output = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) {
    output[i] = raw.charCodeAt(i);
  }
  return output;
}

export function Settings({
  offline,
  projectsDir,
  theme = "dark",
  onToggleTheme,
}: {
  offline: boolean;
  projectsDir?: string;
  theme?: "dark" | "light";
  onToggleTheme?: () => void;
}) {
  const [devices, setDevices] = useState<DeviceInfo[]>([]);
  const [providers, setProviders] = useState<ProvidersResponse | null>(null);
  const [pairName, setPairName] = useState("Mobile Phone");
  const [pairIp, setPairIp] = useState("10.100.0.2");
  const [generatedCode, setGeneratedCode] = useState<string | null>(null);
  const [redeemCode, setRedeemCode] = useState("");
  const [hasToken, setHasToken] = useState(() => Boolean(getStoredToken()));
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (offline) return;
    setError(null);
    try {
      const [devs, prov] = await Promise.all([fetchDevices(), fetchProviders()]);
      setDevices(devs);
      setProviders(prov);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load settings");
    }
  }, [offline]);

  useEffect(() => {
    void load();
  }, [load]);

  async function handleStartPair(e: FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      const res = await startPairing({
        name: pairName,
        wireguard_ip: pairIp,
        permissions: ["read", "approve", "control", "switch_account"],
      });
      setGeneratedCode(res.pair_code);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to start pairing");
    }
  }

  async function handleCompletePair(e: FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      const res = await completePairing(redeemCode.trim());
      setStoredToken(res.bearer_token);
      setHasToken(true);
      setRedeemCode("");
      setMessage(`Paired as ${res.device.name} (${res.device.wireguard_ip})`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to redeem pairing code");
    }
  }

  async function handleEnablePush() {
    setError(null);
    try {
      if (!("serviceWorker" in navigator) || !("PushManager" in window)) {
        throw new Error("Push notifications are not supported in this browser");
      }
      const perm = await Notification.requestPermission();
      if (perm !== "granted") {
        throw new Error("Notification permission denied");
      }
      const pubKey = await fetchVapidPublicKey();
      const reg = await navigator.serviceWorker.ready;
      const appServerKey = urlBase64ToUint8Array(pubKey);
      const sub = await reg.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: appServerKey.buffer as ArrayBuffer,
      });
      await savePushSubscription(sub.toJSON());
      setMessage("Web Push alerts enabled for this device.");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to subscribe to push");
    }
  }

  return (
    <div className="h-full overflow-y-auto bg-zinc-50 p-4 sm:p-6 dark:bg-zinc-950">
      <div className="mx-auto max-w-4xl space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-zinc-200 pb-3 dark:border-zinc-800/80">
          <div>
            <h1 className="text-base font-medium tracking-tight text-zinc-900 dark:text-zinc-100">
              Workspace &amp; Device Settings
            </h1>
            <p className="mt-0.5 text-xs text-zinc-500">
              Configure appearance, WireGuard device pairing, Web Push gates, and inspect CLI providers.
            </p>
          </div>
          {onToggleTheme && (
            <button
              type="button"
              onClick={onToggleTheme}
              className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-200 bg-white px-3 py-1.5 text-xs font-medium text-zinc-800 hover:bg-zinc-100 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-200 dark:hover:bg-zinc-800"
            >
              {theme === "dark" ? (
                <>
                  <Sun className="h-3.5 w-3.5 text-amber-400" />
                  Switch to Light Mode
                </>
              ) : (
                <>
                  <Moon className="h-3.5 w-3.5 text-zinc-600" />
                  Switch to Dark Mode
                </>
              )}
            </button>
          )}
        </div>

        {message && (
          <div className="rounded-lg border border-emerald-300 bg-emerald-50 px-3.5 py-2.5 text-xs text-emerald-800 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300">
            {message}
          </div>
        )}
        {error && (
          <div className="rounded-lg border border-rose-300 bg-rose-50 px-3.5 py-2.5 text-xs text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300">
            {error}
          </div>
        )}

        {projectsDir && (
          <section className="rounded-xl border border-zinc-200 bg-white p-4 dark:border-zinc-800/80 dark:bg-zinc-900/40">
            <div className="flex items-center gap-2 text-xs font-medium text-zinc-900 dark:text-zinc-200">
              <FolderOpen className="h-4 w-4 text-emerald-500 dark:text-emerald-400" weight="duotone" />
              <span>Projects Workspace Root</span>
            </div>
            <p className="mt-1.5 font-mono text-xs text-zinc-600 dark:text-zinc-400">{projectsDir}</p>
          </section>
        )}

        {/* Mobile Pair Redeem */}
        <section className="space-y-3 rounded-xl border border-zinc-200 bg-white p-4 dark:border-zinc-800/80 dark:bg-zinc-900/40">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2 text-xs font-medium text-zinc-900 dark:text-zinc-200">
              <Key className="h-4 w-4 text-emerald-500 dark:text-emerald-400" weight="duotone" />
              <span>Device Pairing &amp; Auth</span>
            </div>
            {hasToken && (
              <button
                type="button"
                onClick={() => {
                  setStoredToken(null);
                  setHasToken(false);
                  setMessage("Cleared local device bearer token.");
                }}
                className="text-xs text-rose-600 hover:underline dark:text-rose-400"
              >
                Clear Stored Token
              </button>
            )}
          </div>

          <form onSubmit={handleCompletePair} className="flex flex-col gap-2 sm:flex-row">
            <input
              type="text"
              placeholder="Paste one-time pair code..."
              value={redeemCode}
              onChange={(e) => setRedeemCode(e.target.value)}
              disabled={offline}
              className="flex-1 rounded-lg border border-zinc-300 bg-zinc-50 px-3 py-2 text-xs text-zinc-900 placeholder:text-zinc-400 focus:border-emerald-500 focus:outline-none disabled:opacity-50 dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-100 dark:placeholder:text-zinc-600"
            />
            <button
              type="submit"
              disabled={offline || !redeemCode.trim()}
              className="rounded-lg bg-emerald-500 px-4 py-2 text-xs font-medium text-zinc-950 transition-colors hover:bg-emerald-400 disabled:opacity-40"
            >
              Pair This Device
            </button>
          </form>

          <div className="pt-1">
            <button
              type="button"
              disabled={offline}
              onClick={() => void handleEnablePush()}
              className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-200 bg-zinc-50 px-3 py-1.5 text-xs font-medium text-zinc-800 hover:border-zinc-300 disabled:opacity-40 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-200 dark:hover:border-zinc-600"
            >
              <BellRinging className="h-3.5 w-3.5 text-emerald-500 dark:text-emerald-400" />
              Enable Generic Lock-Screen Push Alerts
            </button>
          </div>
        </section>

        {/* Generate Pairing Code */}
        <section className="space-y-3 rounded-xl border border-zinc-200 bg-white p-4 dark:border-zinc-800/80 dark:bg-zinc-900/40">
          <div className="flex items-center gap-2 text-xs font-medium text-zinc-900 dark:text-zinc-200">
            <ShieldCheck className="h-4 w-4 text-zinc-500 dark:text-zinc-400" />
            <span>Generate Pairing Code (Host/Admin)</span>
          </div>
          <form onSubmit={handleStartPair} className="grid gap-2 sm:grid-cols-3">
            <input
              type="text"
              value={pairName}
              onChange={(e) => setPairName(e.target.value)}
              disabled={offline}
              placeholder="Device name"
              className="rounded-lg border border-zinc-300 bg-zinc-50 px-3 py-2 text-xs text-zinc-900 dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-100"
            />
            <input
              type="text"
              value={pairIp}
              onChange={(e) => setPairIp(e.target.value)}
              disabled={offline}
              placeholder="WireGuard IP (e.g. 10.100.0.2)"
              className="rounded-lg border border-zinc-300 bg-zinc-50 px-3 py-2 text-xs text-zinc-900 dark:border-zinc-800 dark:bg-zinc-950 dark:text-zinc-100"
            />
            <button
              type="submit"
              disabled={offline}
              className="rounded-lg border border-zinc-300 bg-zinc-100 px-4 py-2 text-xs font-medium text-zinc-900 hover:bg-zinc-200 disabled:opacity-40 dark:border-zinc-700 dark:bg-zinc-800 dark:text-zinc-100 dark:hover:bg-zinc-700"
            >
              Generate Code
            </button>
          </form>
          {generatedCode && (
            <div className="break-all rounded-lg border border-zinc-200 bg-zinc-50 p-3 font-mono text-xs text-emerald-700 dark:border-zinc-800 dark:bg-zinc-950 dark:text-emerald-300">
              {generatedCode}
            </div>
          )}
        </section>

        {/* Paired Devices */}
        <section className="space-y-3 rounded-xl border border-zinc-200 bg-white p-4 dark:border-zinc-800/80 dark:bg-zinc-900/40">
          <div className="flex items-center gap-2 text-xs font-medium text-zinc-900 dark:text-zinc-200">
            <Devices className="h-4 w-4 text-zinc-500 dark:text-zinc-400" />
            <span>Paired Devices ({devices.length})</span>
          </div>
          <div className="space-y-2">
            {devices.map((d) => (
              <div
                key={d.device_id}
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-zinc-200 bg-zinc-50 p-3 text-xs dark:border-zinc-800/80 dark:bg-zinc-950"
              >
                <div>
                  <div className="font-medium text-zinc-900 dark:text-zinc-200">
                    {d.name}{" "}
                    <span className="font-mono text-zinc-500">
                      ({d.wireguard_ip})
                    </span>
                  </div>
                  <div className="mt-0.5 text-[11px] text-zinc-500">
                    {d.permissions.join(", ")} · Push:{" "}
                    {d.has_push_subscription ? "on" : "off"}
                  </div>
                </div>
                {d.revoked_at ? (
                  <span className="text-rose-600 dark:text-rose-400">Revoked</span>
                ) : (
                  d.device_id !== "local-desktop" && (
                    <button
                      type="button"
                      disabled={offline}
                      onClick={() => void revokeDevice(d.device_id).then(() => load())}
                      className="rounded border border-rose-300 px-2.5 py-1 text-[11px] text-rose-700 hover:bg-rose-50 disabled:opacity-40 dark:border-rose-500/30 dark:text-rose-300 dark:hover:bg-rose-500/10"
                    >
                      Revoke
                    </button>
                  )
                )}
              </div>
            ))}
          </div>
        </section>

        {/* Discovered Runtimes */}
        {providers && (
          <section className="space-y-3 rounded-xl border border-zinc-200 bg-white p-4 dark:border-zinc-800/80 dark:bg-zinc-900/40">
            <div className="flex items-center gap-2 text-xs font-medium text-zinc-900 dark:text-zinc-200">
              <Cpu className="h-4 w-4 text-zinc-500 dark:text-zinc-400" />
              <span>Configured Provider Runtimes</span>
            </div>
            <div className="grid gap-3 sm:grid-cols-2">
              {providers.providers.map((p) => (
                <div
                  key={p.runtime_id}
                  className="space-y-1.5 rounded-lg border border-zinc-200 bg-zinc-50 p-3 text-xs dark:border-zinc-800/80 dark:bg-zinc-950"
                >
                  <div className="font-medium text-zinc-900 dark:text-zinc-200">
                    {p.runtime_id}
                  </div>
                  {p.models.length === 0 ? (
                    <div className="text-zinc-500">No active models discovered</div>
                  ) : (
                    <ul className="space-y-1 text-zinc-600 dark:text-zinc-400">
                      {p.models.slice(0, 6).map((m) => (
                        <li
                          key={m.model_id}
                          className="flex justify-between gap-2 text-[11px]"
                        >
                          <span className="truncate font-mono">{m.model_id}</span>
                          <span
                            className={
                              m.enabled
                                ? "text-emerald-600 dark:text-emerald-400"
                                : "text-zinc-400 dark:text-zinc-600"
                            }
                          >
                            {m.enabled ? "ready" : "disabled"}
                          </span>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              ))}
            </div>
          </section>
        )}
      </div>
    </div>
  );
}
